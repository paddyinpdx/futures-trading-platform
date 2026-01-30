import { api } from '@/api/client'
import type {
  ExitCondition,
  RestrictionCriterion,
  TradingProfile,
  TradingProfileSettings,
} from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useSystemStore } from '@/stores/useSystemStore'
import { Check, Copy, Play, Plus, Trash2, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'

// Supported tickers for position and alert watching
const ALLOWED_TICKERS = ['SPX', 'MES1']

export function TradingProfiles() {
  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const [loading, setLoading] = useState(true)
  const [selectedProfile, setSelectedProfile] = useState<TradingProfile | null>(null)
  const [editedSettings, setEditedSettings] = useState<TradingProfileSettings | null>(null)
  const [restrictions, setRestrictions] = useState<RestrictionCriterion[]>([])
  const [hasChanges, setHasChanges] = useState(false)
  const [duplicateDialogOpen, setDuplicateDialogOpen] = useState(false)
  const [duplicateSource, setDuplicateSource] = useState<string | null>(null)
  const [duplicateName, setDuplicateName] = useState('')
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null)
  const setActiveProfile = useSystemStore((s) => s.setActiveProfile)

  const fetchProfiles = useCallback(async () => {
    try {
      setLoading(true)
      const data = await api.getTradingProfiles()
      setProfiles(data.profiles)
      // Auto-select first profile if none selected
      if (!selectedProfile && data.profiles.length > 0) {
        selectProfile(data.profiles[0])
      }
    } catch (error) {
      console.error('Failed to fetch profiles:', error)
      toast.error('Failed to load trading profiles')
    } finally {
      setLoading(false)
    }
  }, [selectedProfile])

  useEffect(() => {
    fetchProfiles()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const selectProfile = (profile: TradingProfile) => {
    setSelectedProfile(profile)
    const settings = JSON.parse(JSON.stringify(profile.settings))

    // Auto-migrate unsupported tickers to SPX
    let migrated = false

    if (settings.position?.ticker && !ALLOWED_TICKERS.includes(settings.position.ticker)) {
      settings.position.ticker = 'SPX'
      migrated = true
    }
    // Also migrate exit_settings watch_ticker
    if (
      settings.management?.exit_settings?.stop_loss?.watch_ticker
      && !ALLOWED_TICKERS.includes(settings.management.exit_settings.stop_loss.watch_ticker)
    ) {
      settings.management.exit_settings.stop_loss.watch_ticker = 'SPX'
      migrated = true
    }

    // Migrate legacy breakeven settings (trigger_pct/lock_pct -> trigger_type/trigger_value)
    const breakeven = settings.management?.exit_settings?.breakeven
    if (
      breakeven?.enabled && breakeven?.trigger_pct !== undefined
      && breakeven?.trigger_type === undefined
    ) {
      settings.management.exit_settings.breakeven = {
        enabled: true,
        trigger_type: 'percentage',
        trigger_value: breakeven.trigger_pct,
      }
      migrated = true
    }

    // Initialize scale_out with defaults if not present, or migrate enabled field
    const positionQty = settings.position?.quantity || 1
    const existingScaleOut = settings.management?.exit_settings?.scale_out
    if (!existingScaleOut) {
      // No scale_out at all - create with enabled: false (user must enable)
      settings.management = {
        ...settings.management,
        exit_settings: {
          ...settings.management?.exit_settings,
          scale_out: {
            enabled: false,
            targets: [
              { points: 20, quantity: positionQty },
              { points: 30, quantity: 0 },
            ],
            runner_breakeven_trigger: null,
          },
        },
      }
      migrated = true
    } else if (existingScaleOut.enabled === undefined) {
      // scale_out exists but no enabled field - default to true for backwards compat
      settings.management.exit_settings.scale_out.enabled = existingScaleOut.targets?.length > 0
      migrated = true
    }
    // Migrate old quantity_pct to quantity if needed
    const scaleOutTargets = settings.management?.exit_settings?.scale_out?.targets
    if (scaleOutTargets?.some((t: { quantity_pct?: number }) => 'quantity_pct' in t)) {
      settings.management.exit_settings.scale_out.targets = scaleOutTargets.map(
        (t: { points: number; quantity_pct?: number; quantity?: number }) => ({
          points: t.points,
          quantity: t.quantity ?? Math.round(positionQty * (t.quantity_pct || 0) / 100),
        }),
      )
      migrated = true
    }

    setEditedSettings(settings)
    setRestrictions(profile.settings.management?.restrictions || [])
    setHasChanges(migrated) // Mark dirty if settings were migrated
  }

  const handleActivate = async (name: string) => {
    try {
      const profile = await api.activateTradingProfile(name)
      const restrictions = profile.settings?.management?.restrictions || []
      setActiveProfile(profile.name, restrictions.length > 0)
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to activate profile:', error)
      toast.error('Failed to activate profile')
    }
  }

  const handleSave = async () => {
    if (!selectedProfile || !editedSettings) return

    // Validate scale_out quantities sum to position quantity
    const scaleOut = editedSettings.management?.exit_settings?.scale_out
    if (scaleOut?.enabled) {
      const positionQty = editedSettings.position?.quantity || 1
      const totalScaleOutQty = (scaleOut.targets || []).reduce(
        (sum: number, t: { quantity?: number }) => sum + (t.quantity || 0),
        0,
      )
      if (totalScaleOutQty !== positionQty) {
        toast.error(
          `Take Profit quantities (${totalScaleOutQty}) must equal position quantity (${positionQty})`,
        )
        return
      }
    }

    try {
      // Strip instrument_type from position - it's derived from ticker on the backend
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      const { instrument_type, ...positionWithoutType } = (editedSettings.position || {}) as Record<
        string,
        unknown
      >

      const settingsToSave = {
        ...editedSettings,
        position: positionWithoutType,
        management: {
          ...editedSettings.management,
          restrictions,
          exit_settings: {
            ...editedSettings.management?.exit_settings,
            scale_out: scaleOut,
          },
        },
      }
      const updated = await api.updateTradingProfile(selectedProfile.name, {
        settings: settingsToSave,
        description: selectedProfile.description || undefined,
      })
      if (updated.is_active) {
        const restrictions = updated.settings?.management?.restrictions || []
        setActiveProfile(updated.name, restrictions.length > 0)
      }
      setHasChanges(false)
      await fetchProfiles()
      // Re-select to get fresh data
      selectProfile(updated)
    } catch (error) {
      console.error('Failed to update profile:', error)
      toast.error('Failed to save profile')
    }
  }

  const handleDuplicate = async () => {
    if (!duplicateSource || !duplicateName.trim()) return

    try {
      const newProfile = await api.duplicateTradingProfile(duplicateSource, {
        new_name: duplicateName.trim(),
      })
      setDuplicateDialogOpen(false)
      setDuplicateName('')
      setDuplicateSource(null)
      await fetchProfiles()
      selectProfile(newProfile)
    } catch (error) {
      console.error('Failed to duplicate profile:', error)
    }
  }

  const handleDelete = async () => {
    if (!deleteTarget) return

    try {
      await api.deleteTradingProfile(deleteTarget)
      setDeleteDialogOpen(false)
      if (selectedProfile?.name === deleteTarget) {
        setSelectedProfile(null)
        setEditedSettings(null)
      }
      setDeleteTarget(null)
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to delete profile:', error)
    }
  }

  const updateSettings = (updates: Partial<TradingProfileSettings>) => {
    if (!editedSettings) return
    setEditedSettings({ ...editedSettings, ...updates })
    setHasChanges(true)
  }

  const updateManagement = (updates: Partial<TradingProfileSettings['management']>) => {
    if (!editedSettings) return
    setEditedSettings({
      ...editedSettings,
      management: { ...editedSettings.management, ...updates },
    })
    setHasChanges(true)
  }

  const updateQualification = (updates: Partial<TradingProfileSettings['qualification']>) => {
    if (!editedSettings) return
    setEditedSettings({
      ...editedSettings,
      qualification: { ...editedSettings.qualification, ...updates },
    })
    setHasChanges(true)
  }

  const addRestriction = () => {
    const newRestriction: RestrictionCriterion = {
      id: crypto.randomUUID(),
      type: 'price',
      operator: 'above',
      ticker: 'SPX',
      value: 6000,
    }
    setRestrictions([...restrictions, newRestriction])
    setHasChanges(true)
  }

  const removeRestriction = (id: string) => {
    setRestrictions(restrictions.filter((r) => r.id !== id))
    setHasChanges(true)
  }

  const updateRestriction = (id: string, updates: Partial<RestrictionCriterion>) => {
    setRestrictions(restrictions.map((r) => (r.id === id ? { ...r, ...updates } : r)))
    setHasChanges(true)
  }

  if (loading) {
    return (
      <div className='flex items-center justify-center h-64'>
        <div className='text-muted-foreground'>Loading profiles...</div>
      </div>
    )
  }

  const currentTicker = editedSettings?.position?.ticker || 'SPX'

  // Helper to get alert type enabled state (handles both old bool and new object format)
  const getAlertTypeEnabled = (alertType: string, defaultEnabled: boolean = true): boolean => {
    const config = editedSettings.qualification.alert_types
      ?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    if (config === undefined) return defaultEnabled
    if (typeof config === 'boolean') return config
    return config?.enabled ?? defaultEnabled
  }

  // Helper to get alert type ticker (handles both old bool and new object format)
  const getAlertTypeTicker = (alertType: string): string => {
    const config = editedSettings.qualification.alert_types
      ?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    if (config === undefined || typeof config === 'boolean') return currentTicker
    return config?.trade_alert_ticker || currentTicker
  }

  // Helper to update alert type with new object format
  const updateAlertType = (alertType: string, enabled: boolean, ticker?: string) => {
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        [alertType]: {
          enabled,
          trade_alert_ticker: ticker || null,
        },
      },
    })
  }

  // Update both death_cross and golden_cross together (they share the MAC source)
  const updateMACAlertType = (enabled: boolean, ticker?: string) => {
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        death_cross: { enabled, trade_alert_ticker: ticker || null },
        golden_cross: { enabled, trade_alert_ticker: ticker || null },
      },
    })
  }

  return (
    <div className='flex gap-6 h-full'>
      {/* Left Column - Profile List */}
      <div className='w-72 flex-shrink-0 space-y-2'>
        <h2 className='text-lg font-semibold mb-4'>Profiles</h2>
        {profiles.map((profile) => (
          <Card
            key={profile.name}
            className={`p-3 cursor-pointer transition-colors ${
              selectedProfile?.name === profile.name
                ? 'border-blue-500 border-2 bg-blue-500/10'
                : profile.is_active
                ? 'border-green-500/50'
                : 'hover:bg-muted/50'
            }`}
            onClick={() => selectProfile(profile)}
          >
            <div className='flex items-center justify-between'>
              <div className='flex items-center gap-2'>
                <span className='font-medium'>{profile.name}</span>
                {profile.is_active && <Badge className='bg-green-600 text-xs'>Active</Badge>}
                {profile.is_system && <Badge variant='secondary' className='text-xs'>System</Badge>}
              </div>
            </div>
            <div className='flex items-center gap-1 mt-2'>
              {!profile.is_active && (
                <Button
                  size='sm'
                  variant='ghost'
                  onClick={(e) => {
                    e.stopPropagation()
                    handleActivate(profile.name)
                  }}
                  className='h-7 px-2 text-green-600 hover:text-green-700 hover:bg-green-500/10'
                >
                  <Play size={12} className='mr-1' />
                  Activate
                </Button>
              )}
              <Button
                size='sm'
                variant='ghost'
                onClick={(e) => {
                  e.stopPropagation()
                  setDuplicateSource(profile.name)
                  setDuplicateName(`${profile.name} (Copy)`)
                  setDuplicateDialogOpen(true)
                }}
                className='h-7 px-2'
              >
                <Copy size={12} />
              </Button>
              {profile.name.toUpperCase() !== 'DEFAULT' && !profile.is_active && (
                <Button
                  size='sm'
                  variant='ghost'
                  onClick={(e) => {
                    e.stopPropagation()
                    setDeleteTarget(profile.name)
                    setDeleteDialogOpen(true)
                  }}
                  className='h-7 px-2 text-red-600 hover:text-red-700 hover:bg-red-500/10'
                >
                  <Trash2 size={12} />
                </Button>
              )}
            </div>
          </Card>
        ))}
      </div>

      {/* Right Column - Edit Form */}
      <div className='flex-1 overflow-y-auto'>
        {selectedProfile && editedSettings
          ? (
            <div className='space-y-6'>
              {/* Header */}
              <div className='flex items-center justify-between sticky top-0 bg-background pb-4 border-b'>
                <div>
                  <h2 className='text-2xl font-bold'>{selectedProfile.name}</h2>
                  {selectedProfile.description && (
                    <p className='text-sm text-muted-foreground'>{selectedProfile.description}</p>
                  )}
                </div>
                <Button
                  onClick={handleSave}
                  disabled={!hasChanges}
                  className='bg-blue-600 hover:bg-blue-700'
                >
                  <Check size={16} className='mr-1' />
                  Save
                </Button>
              </div>

              {/* Position Settings */}
              <Section title='Position'>
                <div className='flex items-end gap-3'>
                  <div className='flex flex-col'>
                    <Label>Ticker</Label>
                    <select
                      value={currentTicker}
                      onChange={(e) => {
                        const ticker = e.target.value
                        updateSettings({
                          position: {
                            ticker,
                            quantity: editedSettings.position?.quantity || 1,
                          },
                        })
                      }}
                      className='w-24 px-2 py-1 border rounded-md bg-background text-sm'
                    >
                      {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                    </select>
                  </div>
                  <span className='text-2xl text-muted-foreground self-center mt-5'>×</span>
                  <div className='flex flex-col'>
                    <Label>Qty</Label>
                    <input
                      type='number'
                      value={editedSettings.position?.quantity || 1}
                      onChange={(e) =>
                        updateSettings({
                          position: {
                            ticker: currentTicker,
                            quantity: parseInt(e.target.value) || 1,
                          },
                        })}
                      className='w-16 px-2 py-1 border rounded-md bg-background text-sm'
                      min={1}
                      max={100}
                    />
                  </div>
                  <div className='flex items-center gap-2'>
                    <Label>Max Open Positions:</Label>
                    <input
                      type='number'
                      value={editedSettings.management.max_open_trades || 3}
                      onChange={(e) =>
                        updateManagement({ max_open_trades: parseInt(e.target.value) || 3 })}
                      className='w-16 px-2 py-1 border rounded-md bg-background text-sm'
                      min={1}
                      max={10}
                    />
                  </div>
                </div>
              </Section>

              {/* Auto-Trade Restrictions (above Entry Settings per Part C) */}
              <Section title='Auto-Trade Restrictions'>
                <div className='space-y-2'>
                  <div className='flex items-center justify-between mb-2'>
                    <span className='text-sm text-muted-foreground'>
                      When restrictions are not met, trades require manual approval
                    </span>
                    <Button size='sm' variant='outline' onClick={addRestriction}>
                      <Plus size={14} className='mr-1' />
                      Add
                    </Button>
                  </div>
                  {restrictions.length === 0
                    ? (
                      <div className='text-sm text-muted-foreground italic'>
                        No restrictions. All qualified trades auto-execute.
                      </div>
                    )
                    : (
                      <div className='space-y-2'>
                        {restrictions.map((r) => (
                          <RestrictionRow
                            key={r.id}
                            restriction={r}
                            onUpdate={(updates) => updateRestriction(r.id, updates)}
                            onRemove={() => removeRestriction(r.id)}
                          />
                        ))}
                      </div>
                    )}
                </div>
              </Section>

              {/* Entry Settings */}
              <Section title='Entry Settings'>
                <div className='space-y-4'>
                  {/* Trade Alerts - each on its own row with ticker dropdown */}
                  <div className='space-y-2'>
                    <Label className='text-sm font-medium'>Trade Alerts</Label>

                    {/* Reversals */}
                    <div className='flex items-center gap-3 ml-4'>
                      <label className='flex items-center gap-2 text-sm w-64'>
                        <input
                          type='checkbox'
                          checked={getAlertTypeEnabled('reversals', true)}
                          onChange={(e) =>
                            updateAlertType(
                              'reversals',
                              e.target.checked,
                              getAlertTypeTicker('reversals'),
                            )}
                          className='h-3.5 w-3.5'
                        />
                        Reversals (REV)
                      </label>
                      <span className='text-sm text-muted-foreground'>for</span>
                      <select
                        value={getAlertTypeTicker('reversals')}
                        onChange={(e) =>
                          updateAlertType(
                            'reversals',
                            getAlertTypeEnabled('reversals'),
                            e.target.value,
                          )}
                        disabled={!getAlertTypeEnabled('reversals', true)}
                        className='px-2 py-1 border rounded bg-background text-sm disabled:opacity-50'
                      >
                        {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                      </select>
                    </div>

                    {/* 5m 8 EMA Cross (death_cross + golden_cross) */}
                    <div className='flex items-center gap-3 ml-4'>
                      <label className='flex items-center gap-2 text-sm w-64'>
                        <input
                          type='checkbox'
                          checked={getAlertTypeEnabled('death_cross', true)
                            && getAlertTypeEnabled('golden_cross', true)}
                          onChange={(e) =>
                            updateMACAlertType(e.target.checked, getAlertTypeTicker('death_cross'))}
                          className='h-3.5 w-3.5'
                        />
                        5m 8 EMA Cross (MAC)
                      </label>
                      <span className='text-sm text-muted-foreground'>for</span>
                      <select
                        value={getAlertTypeTicker('death_cross')}
                        onChange={(e) =>
                          updateMACAlertType(getAlertTypeEnabled('death_cross'), e.target.value)}
                        disabled={!getAlertTypeEnabled('death_cross', true)}
                        className='px-2 py-1 border rounded bg-background text-sm disabled:opacity-50'
                      >
                        {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                      </select>
                    </div>

                    {/* ORB */}
                    <div className='flex items-center gap-3 ml-4'>
                      <label className='flex items-center gap-2 text-sm w-64'>
                        <input
                          type='checkbox'
                          checked={getAlertTypeEnabled('orb', false)}
                          onChange={(e) =>
                            updateAlertType('orb', e.target.checked, getAlertTypeTicker('orb'))}
                          className='h-3.5 w-3.5'
                        />
                        Opening Range Breakout (ORB)
                      </label>
                      <span className='text-sm text-muted-foreground'>for</span>
                      <select
                        value={getAlertTypeTicker('orb')}
                        onChange={(e) =>
                          updateAlertType('orb', getAlertTypeEnabled('orb'), e.target.value)}
                        disabled={!getAlertTypeEnabled('orb', false)}
                        className='px-2 py-1 border rounded bg-background text-sm disabled:opacity-50'
                      >
                        {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                      </select>
                    </div>

                    {/* MES Prior RTH High/Low Scalp (internal level touch alerts) */}
                    <div className='flex items-center gap-3 ml-4 h-7'>
                      <label className='flex items-center gap-2 text-sm'>
                        <input
                          type='checkbox'
                          checked={getAlertTypeEnabled('level_reversal', false)}
                          onChange={(e) =>
                            updateAlertType('level_reversal', e.target.checked, 'SPX')}
                          className='h-3.5 w-3.5'
                        />
                        MES Prior RTH High/Low Scalp (HLS)
                      </label>
                    </div>

                    {/* FVG Reversal */}
                    <div className='flex items-center gap-3 ml-4'>
                      <label className='flex items-center gap-2 text-sm w-64'>
                        <input
                          type='checkbox'
                          checked={getAlertTypeEnabled('fvg_reversal', false)}
                          onChange={(e) =>
                            updateAlertType(
                              'fvg_reversal',
                              e.target.checked,
                              getAlertTypeTicker('fvg_reversal'),
                            )}
                          className='h-3.5 w-3.5'
                        />
                        FVG Reversal (FVGREV)
                      </label>
                      <span className='text-sm text-muted-foreground'>for</span>
                      <select
                        value={getAlertTypeTicker('fvg_reversal')}
                        onChange={(e) =>
                          updateAlertType(
                            'fvg_reversal',
                            getAlertTypeEnabled('fvg_reversal'),
                            e.target.value,
                          )}
                        disabled={!getAlertTypeEnabled('fvg_reversal', false)}
                        className='px-2 py-1 border rounded bg-background text-sm disabled:opacity-50'
                      >
                        {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                      </select>
                    </div>
                  </div>

                  {/* Min Qualified Trade Alert Score */}
                  <div className='flex items-center gap-4'>
                    <Label className='w-56'>Min Qualified Trade Alert Score</Label>
                    <input
                      type='number'
                      value={editedSettings.qualification.min_qualified_trade_alert_score}
                      onChange={(e) =>
                        updateQualification({
                          min_qualified_trade_alert_score: parseInt(e.target.value) || 0,
                        })}
                      className='w-16 px-2 py-1 border rounded-md bg-background text-sm'
                      min={0}
                      max={100}
                    />
                  </div>
                </div>
              </Section>

              {/* Exit Settings */}
              <Section title='Exit Settings'>
                <div className='space-y-3'>
                  {/* Stop Loss */}
                  <UnifiedExitConditionEditor
                    label='Stop Loss'
                    labelColor='text-red-600'
                    condition={editedSettings.management.exit_settings?.stop_loss}
                    onChange={(c) =>
                      updateManagement({
                        exit_settings: {
                          ...editedSettings.management.exit_settings,
                          stop_loss: c,
                        },
                      })}
                    defaultPoints={-15}
                    showPctFromEntry
                  />

                  {/* Trailing Stop (immediately below Stop Loss, no border) */}
                  <div className='flex items-center gap-3 py-2'>
                    <input
                      type='checkbox'
                      checked={editedSettings.management.exit_settings?.trailing?.enabled ?? false}
                      onChange={(e) =>
                        updateManagement({
                          exit_settings: {
                            ...editedSettings.management.exit_settings,
                            trailing: {
                              ...editedSettings.management.exit_settings?.trailing,
                              enabled: e.target.checked,
                              trigger_pct:
                                editedSettings.management.exit_settings?.trailing?.trigger_pct
                                  ?? 30,
                              trail_pct:
                                editedSettings.management.exit_settings?.trailing?.trail_pct ?? 15,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-purple-600 w-24'>Trailing Stop</span>

                    {editedSettings.management.exit_settings?.trailing?.enabled && (
                      <>
                        <span className='text-sm text-muted-foreground'>Trigger at</span>
                        <input
                          type='number'
                          value={editedSettings.management.exit_settings?.trailing?.trigger_pct
                            ?? 30}
                          onChange={(e) =>
                            updateManagement({
                              exit_settings: {
                                ...editedSettings.management.exit_settings,
                                trailing: {
                                  ...editedSettings.management.exit_settings?.trailing,
                                  enabled: true,
                                  trigger_pct: parseFloat(e.target.value) || 30,
                                  trail_pct:
                                    editedSettings.management.exit_settings?.trailing?.trail_pct
                                      ?? 15,
                                },
                              },
                            })}
                          className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                          step='5'
                        />
                        <span className='text-sm text-muted-foreground w-8 -mr-[7px]'>%</span>
                        <span className='text-sm text-muted-foreground'>Trail by</span>
                        <input
                          type='number'
                          value={editedSettings.management.exit_settings?.trailing?.trail_pct ?? 15}
                          onChange={(e) =>
                            updateManagement({
                              exit_settings: {
                                ...editedSettings.management.exit_settings,
                                trailing: {
                                  ...editedSettings.management.exit_settings?.trailing,
                                  enabled: true,
                                  trigger_pct:
                                    editedSettings.management.exit_settings?.trailing?.trigger_pct
                                      ?? 30,
                                  trail_pct: parseFloat(e.target.value) || 15,
                                },
                              },
                            })}
                          className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                          step='5'
                        />
                        <span className='text-sm text-muted-foreground w-8'>%</span>
                      </>
                    )}
                  </div>

                  {/* Breakeven */}
                  <div className='flex items-center gap-3 py-2'>
                    <input
                      type='checkbox'
                      checked={editedSettings.management.exit_settings?.breakeven?.enabled ?? false}
                      onChange={(e) =>
                        updateManagement({
                          exit_settings: {
                            ...editedSettings.management.exit_settings,
                            breakeven: e.target.checked
                              ? {
                                enabled: true,
                                trigger_type:
                                  editedSettings.management.exit_settings?.breakeven?.trigger_type
                                    ?? 'points',
                                trigger_value:
                                  editedSettings.management.exit_settings?.breakeven?.trigger_value
                                    ?? 10,
                              }
                              : undefined,
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-amber-600 w-24'>Breakeven</span>

                    {editedSettings.management.exit_settings?.breakeven?.enabled && (
                      <>
                        <select
                          value={editedSettings.management.exit_settings?.breakeven?.trigger_type
                            ?? 'points'}
                          onChange={(e) =>
                            updateManagement({
                              exit_settings: {
                                ...editedSettings.management.exit_settings,
                                breakeven: {
                                  enabled: true,
                                  trigger_type: e.target.value as 'points' | 'percentage',
                                  trigger_value: e.target.value === 'points' ? 10 : 35,
                                },
                              },
                            })}
                          className='px-2 py-1.5 border rounded bg-background text-sm'
                        >
                          <option value='points'>Points from Entry</option>
                          <option value='percentage'>Percentage Gain</option>
                        </select>
                        <input
                          type='number'
                          value={editedSettings.management.exit_settings?.breakeven?.trigger_value
                            ?? 10}
                          onChange={(e) =>
                            updateManagement({
                              exit_settings: {
                                ...editedSettings.management.exit_settings,
                                breakeven: {
                                  enabled: true,
                                  trigger_type:
                                    editedSettings.management.exit_settings?.breakeven?.trigger_type
                                      ?? 'points',
                                  trigger_value: parseFloat(e.target.value) || 10,
                                },
                              },
                            })}
                          className='w-20 px-2 py-1.5 border rounded bg-background text-sm'
                          step={editedSettings.management.exit_settings?.breakeven?.trigger_type
                              === 'percentage'
                            ? '5'
                            : '1'}
                        />
                        <span className='text-sm text-muted-foreground w-8'>
                          {editedSettings.management.exit_settings?.breakeven?.trigger_type
                              === 'percentage'
                            ? '%'
                            : 'pts'}
                        </span>
                      </>
                    )}
                  </div>

                  {/* Tiered Profit Taking (Scale-Out) */}
                  <div className='py-2'>
                    <div className='flex items-center gap-3 mb-2'>
                      <input
                        type='checkbox'
                        checked={editedSettings.management.exit_settings?.scale_out?.enabled
                          ?? false}
                        onChange={(e) => {
                          const currentScaleOut = editedSettings.management.exit_settings?.scale_out
                          const positionQty = editedSettings.position?.quantity || 1
                          updateManagement({
                            exit_settings: {
                              ...editedSettings.management.exit_settings,
                              scale_out: e.target.checked
                                ? {
                                  enabled: true,
                                  targets: currentScaleOut?.targets || [
                                    { points: 20, quantity: positionQty },
                                    { points: 30, quantity: 0 },
                                  ],
                                  runner_breakeven_trigger:
                                    currentScaleOut?.runner_breakeven_trigger ?? null,
                                }
                                : {
                                  ...currentScaleOut,
                                  enabled: false,
                                },
                            },
                          })
                        }}
                        className='h-4 w-4'
                      />
                      <span className='text-sm font-medium text-green-600 w-24'>Take Profit</span>
                      <span className='text-xs text-muted-foreground'>
                        (tiered exits - second row 0 = single exit)
                      </span>
                    </div>

                    {editedSettings.management.exit_settings?.scale_out?.enabled && (
                      <>
                        {/* Target 1 */}
                        <div className='flex items-center gap-2 ml-4 mb-1'>
                          <input
                            type='number'
                            min='0'
                            max={(editedSettings.position?.quantity || 1)
                              - (editedSettings.management.exit_settings?.scale_out?.targets?.[1]
                                ?.quantity ?? 0)}
                            value={Number(
                              editedSettings.management.exit_settings?.scale_out?.targets?.[0]
                                ?.quantity ?? editedSettings.position?.quantity ?? 1,
                            )}
                            onChange={(e) => {
                              const positionQty = editedSettings.position?.quantity || 1
                              const target2Qty =
                                editedSettings.management.exit_settings?.scale_out?.targets?.[1]
                                  ?.quantity ?? 0
                              const maxQty = positionQty - target2Qty
                              const qty = Math.min(
                                maxQty,
                                Math.max(0, parseInt(e.target.value) || 0),
                              )
                              const currentScaleOut = editedSettings.management.exit_settings
                                ?.scale_out
                              const targets = [...(currentScaleOut?.targets || [])]
                              if (targets.length === 0) {
                                targets.push({ points: 20, quantity: qty })
                              } else {
                                targets[0] = { ...targets[0], quantity: qty }
                              }
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  scale_out: { ...currentScaleOut, enabled: true, targets },
                                },
                              })
                            }}
                            className='w-14 h-7 text-sm px-2 rounded border bg-background'
                          />
                          <span className='text-xs text-muted-foreground w-12'>
                            ({Math.round(
                              ((editedSettings.management.exit_settings?.scale_out?.targets?.[0]
                                ?.quantity ?? editedSettings.position?.quantity ?? 1)
                                / (editedSettings.position?.quantity || 1)) * 100,
                            )}%)
                          </span>
                          <span className='text-sm text-muted-foreground'>@</span>
                          <input
                            type='number'
                            min='1'
                            value={editedSettings.management.exit_settings?.scale_out?.targets?.[0]
                              ?.points ?? 20}
                            onChange={(e) => {
                              const points = Math.max(1, parseFloat(e.target.value) || 1)
                              const currentScaleOut = editedSettings.management.exit_settings
                                ?.scale_out
                              const targets = [...(currentScaleOut?.targets || [])]
                              const positionQty = editedSettings.position?.quantity || 1
                              if (targets.length === 0) {
                                targets.push({ points, quantity: positionQty })
                              } else {
                                targets[0] = { ...targets[0], points }
                              }
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  scale_out: { ...currentScaleOut, enabled: true, targets },
                                },
                              })
                            }}
                            className='w-16 h-7 text-sm px-2 rounded border bg-background'
                          />
                          <span className='text-sm text-muted-foreground'>pts</span>
                        </div>

                        {/* Target 2 */}
                        <div className='flex items-center gap-2 ml-4 mb-2'>
                          <input
                            type='number'
                            min='0'
                            max={(editedSettings.position?.quantity || 1)
                              - (editedSettings.management.exit_settings?.scale_out?.targets?.[0]
                                ?.quantity ?? 0)}
                            value={Number(
                              editedSettings.management.exit_settings?.scale_out?.targets?.[1]
                                ?.quantity ?? 0,
                            )}
                            onChange={(e) => {
                              const positionQty = editedSettings.position?.quantity || 1
                              const target1Qty =
                                editedSettings.management.exit_settings?.scale_out?.targets?.[0]
                                  ?.quantity ?? 0
                              const maxQty = positionQty - target1Qty
                              const qty = Math.min(
                                maxQty,
                                Math.max(0, parseInt(e.target.value) || 0),
                              )
                              const currentScaleOut = editedSettings.management.exit_settings
                                ?.scale_out
                              const targets = [...(currentScaleOut?.targets || [])]
                              // Ensure target 1 exists
                              if (targets.length === 0) {
                                targets.push({ points: 20, quantity: positionQty })
                              }
                              // Set or update target 2
                              if (targets.length === 1) {
                                targets.push({ points: 30, quantity: qty })
                              } else {
                                targets[1] = { ...targets[1], quantity: qty }
                              }
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  scale_out: { ...currentScaleOut, enabled: true, targets },
                                },
                              })
                            }}
                            className='w-14 h-7 text-sm px-2 rounded border bg-background'
                          />
                          <span className='text-xs text-muted-foreground w-12'>
                            ({Math.round(
                              ((editedSettings.management.exit_settings?.scale_out?.targets?.[1]
                                ?.quantity ?? 0) / (editedSettings.position?.quantity || 1)) * 100,
                            )}%)
                          </span>
                          <span className='text-sm text-muted-foreground'>@</span>
                          <input
                            type='number'
                            min='1'
                            value={editedSettings.management.exit_settings?.scale_out?.targets?.[1]
                              ?.points ?? 30}
                            onChange={(e) => {
                              const points = Math.max(1, parseFloat(e.target.value) || 1)
                              const currentScaleOut = editedSettings.management.exit_settings
                                ?.scale_out
                              const targets = [...(currentScaleOut?.targets || [])]
                              const positionQty = editedSettings.position?.quantity || 1
                              // Ensure target 1 exists
                              if (targets.length === 0) {
                                targets.push({ points: 20, quantity: positionQty })
                              }
                              // Set or update target 2
                              if (targets.length === 1) {
                                targets.push({ points, quantity: 0 })
                              } else {
                                targets[1] = { ...targets[1], points }
                              }
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  scale_out: { ...currentScaleOut, enabled: true, targets },
                                },
                              })
                            }}
                            className='w-16 h-7 text-sm px-2 rounded border bg-background'
                            disabled={(editedSettings.management.exit_settings?.scale_out?.targets
                              ?.[1]?.quantity ?? 0) === 0}
                          />
                          <span className='text-sm text-muted-foreground'>pts</span>
                        </div>

                        {/* Validation warning */}
                        {(() => {
                          const positionQty = editedSettings.position?.quantity || 1
                          const targets =
                            editedSettings.management.exit_settings?.scale_out?.targets || []
                          const totalQty = targets.reduce(
                            (sum: number, t: { quantity?: number }) => sum + (t.quantity || 0),
                            0,
                          )
                          if (totalQty !== positionQty) {
                            return (
                              <div className='ml-4 text-xs text-red-500 font-medium'>
                                ⚠ Quantities must equal position size ({totalQty} ≠ {positionQty})
                              </div>
                            )
                          }
                          return null
                        })()}

                        {/* Note about MES Prior RTH High/Low Scalp */}
                        <div className='ml-4 text-xs text-muted-foreground/70 italic'>
                          Note: Does not apply to MES Prior RTH High/Low Scalp (HLS) — those use
                          backtest-optimized settings.
                        </div>
                      </>
                    )}
                  </div>

                  {/* Loss of 5m 8 EMA */}
                  <div className='flex items-center gap-3 py-2'>
                    <input
                      type='checkbox'
                      checked={editedSettings.management.exit_settings?.ema_exit?.enabled ?? false}
                      onChange={(e) =>
                        updateManagement({
                          exit_settings: {
                            ...editedSettings.management.exit_settings,
                            ema_exit: e.target.checked
                              ? {
                                enabled: true,
                                timeframe: '5m',
                                period: 8,
                                reclaim_minutes: 10,
                              }
                              : undefined,
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-cyan-600 w-24'>EMA Exit</span>
                    <span className='text-sm text-muted-foreground'>
                      Exit when price crosses 5m 8 EMA against position
                    </span>
                  </div>
                </div>
              </Section>
            </div>
          )
          : (
            <div className='flex items-center justify-center h-64 text-muted-foreground'>
              Select a profile to edit
            </div>
          )}
      </div>

      {/* Duplicate Dialog */}
      <Dialog open={duplicateDialogOpen} onOpenChange={setDuplicateDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Duplicate Profile</DialogTitle>
            <DialogDescription>
              Create a copy of "{duplicateSource}" with a new name
            </DialogDescription>
          </DialogHeader>
          <div className='py-4'>
            <label className='text-sm font-medium'>New Profile Name</label>
            <input
              type='text'
              value={duplicateName}
              onChange={(e) => setDuplicateName(e.target.value)}
              className='w-full mt-2 px-2 py-1 border rounded-md bg-background text-sm'
              placeholder='Enter profile name'
            />
          </div>
          <DialogFooter>
            <Button variant='outline' onClick={() => setDuplicateDialogOpen(false)}>
              Cancel
            </Button>
            <Button onClick={handleDuplicate} disabled={!duplicateName.trim()}>
              Create Copy
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete Dialog */}
      <Dialog open={deleteDialogOpen} onOpenChange={setDeleteDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete Profile</DialogTitle>
            <DialogDescription>
              Are you sure you want to delete "{deleteTarget}"? This action cannot be undone.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant='outline' onClick={() => setDeleteDialogOpen(false)}>
              Cancel
            </Button>
            <Button variant='destructive' onClick={handleDelete}>
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

// Helper Components
function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className='space-y-4'>
      <h3 className='text-lg font-semibold'>{title}</h3>
      {children}
    </div>
  )
}

function Label({ children, className = '' }: { children: React.ReactNode; className?: string }) {
  return <label className={`text-sm text-muted-foreground ${className}`}>{children}</label>
}

// Restriction Row Component
function RestrictionRow({
  restriction,
  onUpdate,
  onRemove,
}: {
  restriction: RestrictionCriterion
  onUpdate: (updates: Partial<RestrictionCriterion>) => void
  onRemove: () => void
}) {
  return (
    <div className='flex items-center gap-2 p-2 border rounded-md bg-card'>
      <select
        value={restriction.type}
        onChange={(e) => {
          const type = e.target.value as 'price' | 'time'
          onUpdate({
            type,
            operator: type === 'price' ? 'above' : 'after',
            ticker: type === 'price' ? 'SPX' : undefined,
            value: type === 'price' ? 6000 : '09:00',
          })
        }}
        className='px-2 py-1 border rounded bg-background text-sm'
      >
        <option value='price'>Price</option>
        <option value='time'>Time</option>
      </select>

      {restriction.type === 'price'
        ? (
          <>
            <select
              value={restriction.ticker || 'SPX'}
              onChange={(e) => onUpdate({ ticker: e.target.value })}
              className='px-2 py-1 border rounded bg-background text-sm'
            >
              {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
            </select>
            <select
              value={restriction.operator}
              onChange={(e) => onUpdate({ operator: e.target.value as 'above' | 'below' })}
              className='px-2 py-1 border rounded bg-background text-sm'
            >
              <option value='above'>above</option>
              <option value='below'>below</option>
            </select>
            <input
              type='number'
              value={typeof restriction.value === 'number' ? restriction.value : 6000}
              onChange={(e) => onUpdate({ value: parseFloat(e.target.value) || 0 })}
              className='w-24 px-2 py-1 border rounded bg-background text-sm'
            />
          </>
        )
        : (
          <>
            <span className='text-sm text-muted-foreground'>Time</span>
            <select
              value={restriction.operator}
              onChange={(e) => onUpdate({ operator: e.target.value as 'after' | 'before' })}
              className='px-2 py-1 border rounded bg-background text-sm'
            >
              <option value='after'>after</option>
              <option value='before'>before</option>
            </select>
            <input
              type='time'
              value={typeof restriction.value === 'string' ? restriction.value : '09:00'}
              onChange={(e) => onUpdate({ value: e.target.value })}
              className='px-2 py-1 border rounded bg-background text-sm'
            />
            <span className='text-sm text-muted-foreground'>PT</span>
          </>
        )}

      <Button
        size='sm'
        variant='ghost'
        onClick={onRemove}
        className='ml-auto text-red-500 hover:text-red-600 hover:bg-red-500/10'
      >
        <X size={14} />
      </Button>
    </div>
  )
}

// Unified Exit Condition Editor - simplified for futures trading
interface UnifiedExitConditionEditorProps {
  label: string
  labelColor: string
  condition?: ExitCondition
  onChange: (condition: ExitCondition | undefined) => void
  defaultPoints: number
  showPctFromEntry?: boolean
}

function UnifiedExitConditionEditor(
  { label, labelColor, condition, onChange, defaultPoints, showPctFromEntry }:
    UnifiedExitConditionEditorProps,
) {
  const [enabled, setEnabled] = useState(!!condition)

  useEffect(() => {
    // Sync local state with prop changes
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setEnabled(!!condition)
  }, [condition])

  const handleToggle = (checked: boolean) => {
    setEnabled(checked)
    if (checked && !condition) {
      onChange({
        watch_ticker: 'SPX',
        points_from_entry: defaultPoints,
      })
    } else if (!checked) {
      onChange(undefined)
    }
  }

  // Determine target type from condition
  // Use != null to check for both null and undefined (API returns null for unused fields)
  const targetType = condition?.static_price != null
    ? 'static_price'
    : condition?.pct_from_entry != null
    ? 'pct_from_entry'
    : 'points_from_entry'

  const handleTypeChange = (newType: string) => {
    if (!condition) return
    const newCondition: ExitCondition = { watch_ticker: condition.watch_ticker }
    if (newType === 'static_price') {
      newCondition.static_price = 6000
    } else if (newType === 'pct_from_entry') {
      // Convert points to a sensible default percentage
      newCondition.pct_from_entry = defaultPoints > 0 ? 50 : -30
    } else {
      newCondition.points_from_entry = defaultPoints
    }
    onChange(newCondition)
  }

  const handleValueChange = (value: number) => {
    if (!condition) return
    if (targetType === 'static_price') {
      onChange({
        ...condition,
        static_price: value,
        points_from_entry: undefined,
        pct_from_entry: undefined,
      })
    } else if (targetType === 'pct_from_entry') {
      onChange({
        ...condition,
        pct_from_entry: value,
        points_from_entry: undefined,
        static_price: undefined,
      })
    } else {
      onChange({
        ...condition,
        points_from_entry: value,
        static_price: undefined,
        pct_from_entry: undefined,
      })
    }
  }

  const currentValue = targetType === 'static_price'
    ? condition?.static_price || 6000
    : targetType === 'pct_from_entry'
    ? condition?.pct_from_entry || (defaultPoints > 0 ? 50 : -30)
    : condition?.points_from_entry || defaultPoints

  return (
    <div className='flex items-center gap-3 py-2'>
      <input
        type='checkbox'
        checked={enabled}
        onChange={(e) => handleToggle(e.target.checked)}
        className='h-4 w-4'
      />
      <span className={`text-sm font-medium w-24 ${labelColor}`}>{label}</span>

      {enabled && condition && (
        <>
          <select
            value={targetType}
            onChange={(e) => handleTypeChange(e.target.value)}
            className='px-2 py-1.5 border rounded bg-background text-sm'
          >
            <option value='points_from_entry'>Points from Entry</option>
            {showPctFromEntry && <option value='pct_from_entry'>% from Entry</option>}
            <option value='static_price'>Static Price</option>
          </select>

          <input
            type='number'
            value={currentValue}
            onChange={(e) => handleValueChange(parseFloat(e.target.value) || 0)}
            className='w-24 px-2 py-1.5 border rounded bg-background text-sm'
            step={targetType === 'pct_from_entry' ? '5' : '0.5'}
          />

          <span className='text-sm text-muted-foreground w-8'>
            {targetType === 'pct_from_entry'
              ? '%'
              : targetType === 'points_from_entry'
              ? 'pts'
              : ''}
          </span>
        </>
      )}
    </div>
  )
}
