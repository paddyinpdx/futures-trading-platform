import { api } from '@/api/client'
import type {
  RestrictionCriterion,
  TimeWindow,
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
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { useSystemStore } from '@/stores/useSystemStore'
import { Check, Copy, Info, Play, Plus, Trash2, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'

// Supported position tickers (micro futures only)
const ALLOWED_TICKERS = ['MES1', 'MNQ1']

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
      // Auto-select BACKTEST profile, then fall back to first
      if (!selectedProfile && data.profiles.length > 0) {
        const backtestProfile = data.profiles.find(
          (p: TradingProfile) => p.name === 'BACKTEST',
        )
        selectProfile(backtestProfile ?? data.profiles[0])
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

    // Initialize take_profit with defaults if not present
    if (!settings.management?.exit_settings?.take_profit) {
      settings.management = {
        ...settings.management,
        exit_settings: {
          ...settings.management?.exit_settings,
          take_profit: {
            min_level_distance_points: 20,
          },
        },
      }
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

    // Validate take_profit.key_level.quantity < position.quantity when remainder is also enabled
    const takeProfit = editedSettings.management?.exit_settings?.take_profit
    if (takeProfit?.key_level?.enabled && takeProfit?.remainder?.enabled) {
      const positionQty = editedSettings.position?.quantity || 1
      if ((takeProfit.key_level.quantity ?? 1) >= positionQty) {
        toast.error(
          `Key level quantity (${takeProfit.key_level.quantity}) must be less than position quantity (${positionQty}) when remainder is enabled`,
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

      const settingsToSave: TradingProfileSettings = {
        ...editedSettings,
        position: positionWithoutType as unknown as TradingProfileSettings['position'],
        management: {
          ...editedSettings.management,
          restrictions,
          exit_settings: editedSettings.management?.exit_settings,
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

  if (!editedSettings) {
    return (
      <div className='flex items-center justify-center h-64'>
        <div className='text-muted-foreground'>Select a profile to edit</div>
      </div>
    )
  }

  const currentTicker = editedSettings.position?.ticker || 'MES1'

  // Helper to get alert type enabled state (handles both old bool and new object format)
  const getAlertTypeEnabled = (alertType: string): boolean => {
    const config = editedSettings.qualification.alert_types
      ?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    if (config === undefined) return false
    if (typeof config === 'boolean') return config
    return config?.enabled ?? false
  }

  // Helper to update alert type enabled state (preserves other fields like allowed_windows)
  const updateAlertType = (alertType: string, enabled: boolean) => {
    const existing = editedSettings.qualification.alert_types
      ?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    const base = typeof existing === 'object' && existing !== null ? existing : {}
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        [alertType]: { ...base, enabled },
      },
    })
  }

  // Helper to get allowed_windows for an alert type (empty array if none)
  const getWindows = (alertType: string): TimeWindow[] => {
    const config = editedSettings.qualification.alert_types
      ?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    if (!config || typeof config === 'boolean') return []
    return config.allowed_windows ?? []
  }

  const addWindow = (alertType: string) => {
    const windows = getWindows(alertType)
    if (windows.length >= 6) return
    const existing = editedSettings.qualification.alert_types
      ?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    const base = typeof existing === 'object' && existing !== null ? existing : {}
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        [alertType]: {
          ...base,
          allowed_windows: [...windows, { enabled: true, start: '06:30', end: '13:00' }],
        },
      },
    })
  }

  const removeWindow = (alertType: string, index: number) => {
    const windows = getWindows(alertType)
    const existing = editedSettings.qualification.alert_types
      ?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    const base = typeof existing === 'object' && existing !== null ? existing : {}
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        [alertType]: {
          ...base,
          allowed_windows: windows.filter((_, i) => i !== index),
        },
      },
    })
  }

  const updateWindow = (alertType: string, index: number, updates: Partial<TimeWindow>) => {
    const windows = getWindows(alertType)
    const existing = editedSettings.qualification.alert_types
      ?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    const base = typeof existing === 'object' && existing !== null ? existing : {}
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        [alertType]: {
          ...base,
          allowed_windows: windows.map((w, i) => (i === index ? { ...w, ...updates } : w)),
        },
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
                  <div className='flex items-center gap-2'>
                    <Label>Daily Loss Limit ($):</Label>
                    <input
                      type='number'
                      value={editedSettings.management.daily_loss_limit ?? ''}
                      onChange={(e) => {
                        const val = e.target.value
                        updateManagement({
                          daily_loss_limit: val === '' ? null : parseFloat(val) || null,
                        })
                      }}
                      className='w-20 px-2 py-1 border rounded-md bg-background text-sm'
                      min={0}
                      step={50}
                      placeholder='Off'
                    />
                  </div>
                  <div
                    className='flex items-center gap-2'
                    title='Block new auto-trades after this time during RTH (PT). Does not apply during extended hours. Leave empty to disable.'
                  >
                    <Label>Last Entry (RTH):</Label>
                    <input
                      type='time'
                      value={editedSettings.management.last_entry_time_during_rth ?? ''}
                      onChange={(e) => {
                        const val = e.target.value
                        updateManagement({
                          last_entry_time_during_rth: val === '' ? null : val,
                        })
                      }}
                      className='w-28 px-2 py-1 border rounded-md bg-background text-sm'
                    />
                  </div>
                </div>
                <div className='flex flex-wrap gap-x-6 gap-y-2 mt-2'>
                  <div
                    className='flex items-center gap-2'
                    title='When enabled, new trades can be opened outside RTH (up to 14:15 PT, after 15:00 PT). Extended hours alerts are visible in the Alerts view.'
                  >
                    <input
                      type='checkbox'
                      id='allow_opening_trades_during_extended_hours'
                      checked={editedSettings.management.allow_opening_trades_during_extended_hours
                        ?? false}
                      onChange={(e) =>
                        updateManagement({
                          allow_opening_trades_during_extended_hours: e.target.checked,
                        })}
                      className='h-4 w-4'
                    />
                    <Label htmlFor='allow_opening_trades_during_extended_hours'>
                      Allow opening trades during extended hours
                    </Label>
                  </div>
                  <div
                    className='flex items-center gap-2'
                    title='When enabled, all open trades are auto-closed 1 minute before market close. Disable to let trades carry over past RTH.'
                  >
                    <input
                      type='checkbox'
                      id='close_trades_at_end_of_rth'
                      checked={editedSettings.management.close_trades_at_end_of_rth ?? true}
                      onChange={(e) =>
                        updateManagement({ close_trades_at_end_of_rth: e.target.checked })}
                      className='h-4 w-4'
                    />
                    <Label htmlFor='close_trades_at_end_of_rth'>Close trades at end of RTH</Label>
                  </div>
                </div>
              </Section>

              {/* Auto-Trade Restrictions (above Entry Settings per Part C) */}
              <Section
                title='Auto-Trade Restrictions'
                action={
                  <Button size='sm' variant='outline' onClick={addRestriction}>
                    <Plus size={14} className='mr-1' />
                    Add
                  </Button>
                }
              >
                <div className='space-y-2'>
                  <span className='text-sm text-muted-foreground'>
                    When restrictions are not met, trades require manual approval
                  </span>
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

              {/* Qualification Gates */}
              <Section title='Qualification Gates'>
                <p className='text-xs text-muted-foreground -mt-2'>
                  Block trades when market conditions have a high probability of trade failures. All
                  gates disabled by default.
                </p>
                <div className='space-y-3'>
                  <p className='text-[11px] text-muted-foreground/70 font-semibold uppercase tracking-widest mt-1'>
                    Market Regime
                  </p>
                  {/* Choppiness */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.choppiness?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            choppiness: {
                              ...editedSettings.qualification?.gates?.choppiness,
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>
                      Choppiness
                    </span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>Choppiness Gate</p>
                          <p>
                            Blocks when Choppiness Index is too high (choppy, non-directional
                            market). Scale 0–100: 0–38 directional, 38–61.8 transitional, 61.8–100
                            choppy. Uses COND indicator's choppiness value. Missing data = pass.
                          </p>
                          <p className='mt-1 text-blue-200'>
                            Setting: max_choppiness threshold (default 61.8).
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>

                    {editedSettings.qualification?.gates?.choppiness?.enabled && (
                      <>
                        <span className='text-sm text-muted-foreground'>Max</span>
                        <input
                          type='number'
                          value={editedSettings.qualification?.gates?.choppiness
                            ?.max_choppiness ?? 61.8}
                          onChange={(e) =>
                            updateQualification({
                              gates: {
                                ...editedSettings.qualification?.gates,
                                choppiness: {
                                  ...editedSettings.qualification?.gates?.choppiness,
                                  enabled: true,
                                  max_choppiness: parseFloat(e.target.value) || 61.8,
                                },
                              },
                            })}
                          className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                          step='0.1'
                          min='0'
                          max='100'
                        />
                      </>
                    )}
                  </div>

                  {/* Ranging Market */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.ranging_market?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            ranging_market: {
                              ...editedSettings.qualification?.gates?.ranging_market,
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>Ranging Market</span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>Ranging Market Gate</p>
                          <p className='mb-1'>
                            Blocks trades when the market is ranging. Uses{' '}
                            <span className='font-mono text-xs'>price_structure</span> and{' '}
                            <span className='font-mono text-xs'>momentum_state</span>{' '}
                            from the COND indicator.
                          </p>
                          <p className='mb-1'>
                            <strong>Block all:</strong>{' '}
                            Blocks any trade when price_structure = "Ranging".
                          </p>
                          <p className='mb-1'>
                            <strong>Opposing momentum only:</strong>{' '}
                            Only blocks when ranging AND momentum is accelerating against the trade
                            direction (e.g., bullish trade + BearAccel = blocked, bullish trade +
                            BullAccel = pass).
                          </p>
                          <p className='text-blue-200 text-xs'>Missing data = pass.</p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>

                    {editedSettings.qualification?.gates?.ranging_market?.enabled && (
                      <div className='flex items-center gap-3 text-sm'>
                        <label className='flex items-center gap-1.5 cursor-pointer'>
                          <input
                            type='radio'
                            name='ranging_market_mode'
                            checked={(editedSettings.qualification?.gates?.ranging_market?.mode
                              ?? 'block_all') === 'block_all'}
                            onChange={() =>
                              updateQualification({
                                gates: {
                                  ...editedSettings.qualification?.gates,
                                  ranging_market: {
                                    enabled: true,
                                    mode: 'block_all',
                                  },
                                },
                              })}
                            className='h-3.5 w-3.5'
                          />
                          <span className='text-muted-foreground'>Block all</span>
                        </label>
                        <label className='flex items-center gap-1.5 cursor-pointer'>
                          <input
                            type='radio'
                            name='ranging_market_mode'
                            checked={editedSettings.qualification?.gates?.ranging_market?.mode
                              === 'block_opposing_momentum_only'}
                            onChange={() =>
                              updateQualification({
                                gates: {
                                  ...editedSettings.qualification?.gates,
                                  ranging_market: {
                                    enabled: true,
                                    mode: 'block_opposing_momentum_only',
                                  },
                                },
                              })}
                            className='h-3.5 w-3.5'
                          />
                          <span className='text-muted-foreground'>
                            Block opposing momentum only
                          </span>
                        </label>
                      </div>
                    )}
                  </div>

                  <p className='text-[11px] text-muted-foreground/70 font-semibold uppercase tracking-widest mt-3'>
                    Momentum & Conviction
                  </p>
                  {/* Conviction Fading */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.conviction_fading?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            conviction_fading: {
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>
                      Conviction Fading
                    </span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>Conviction Fading Gate</p>
                          <p>
                            Blocks trades when opposing conviction is NOT fading. Bullish trades
                            require bear_conviction_fading = true (bears losing steam). Bearish
                            trades require bull_conviction_fading = true. Uses COND indicator's
                            conviction fading booleans. Missing data = pass.
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  </div>

                  {/* Freight Train */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.freight_train?.enabled ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            freight_train: { enabled: e.target.checked },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>Freight Train</span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>Freight Train Gate</p>
                          <p>
                            Blocks trades against accelerating momentum. Bullish trades blocked by
                            BearAccel; bearish blocked by BullAccel. Uses COND indicator's
                            momentum_state. Aligned or decelerating momentum passes. Missing data =
                            pass.
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  </div>

                  {/* ADX Exhaustion */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.adx_exhaustion?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            adx_exhaustion: {
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>
                      ADX Exhaustion
                    </span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>ADX Exhaustion Gate</p>
                          <p>
                            Blocks reversals when the prior trend is still strong (NOT exhausted).
                            ADX (0–100) measures trend strength. When adx_exhausted = false, trend
                            is still strong — bad for reversals. Only passes when ADX is dropping.
                            Uses COND indicator's adx_exhausted boolean. Missing data = pass.
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  </div>
                  <p className='text-[11px] text-muted-foreground/70 font-semibold uppercase tracking-widest mt-3'>
                    Trade Stacking
                  </p>
                  {/* REV One Per Direction */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.duplicate_rev_direction?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            duplicate_rev_direction: {
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>
                      REV: One Per Direction
                    </span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>REV One Per Direction Gate</p>
                          <p>
                            Blocks REV/REVM trade alerts when there is already an open trade from a
                            REV/REVM alert in the same direction. Prevents stacking multiple REV
                            trades from consecutive candles.
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  </div>

                  {/* REV Counter-FVGREV */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.rev_counter_fvgrev?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            rev_counter_fvgrev: {
                              ...editedSettings.qualification?.gates?.rev_counter_fvgrev,
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>
                      REV Counter-FVGREV
                    </span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>REV Counter-FVGREV Gate</p>
                          <p>
                            Blocks REV/REVM trade alerts that oppose an open FVGREV trade when the
                            alert prices are close together. Protects FVGREV zone plays from being
                            contradicted by nearby REV noise.
                          </p>
                          <p className='mt-1 text-blue-200'>
                            Settings: max_distance in pts (default 20).
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>

                    {editedSettings.qualification?.gates?.rev_counter_fvgrev?.enabled && (
                      <>
                        <span className='text-sm text-muted-foreground'>Max distance</span>
                        <input
                          type='number'
                          value={editedSettings.qualification?.gates?.rev_counter_fvgrev
                            ?.max_distance ?? 20}
                          onChange={(e) =>
                            updateQualification({
                              gates: {
                                ...editedSettings.qualification?.gates,
                                rev_counter_fvgrev: {
                                  ...editedSettings.qualification?.gates?.rev_counter_fvgrev,
                                  enabled: true,
                                  max_distance: parseFloat(e.target.value) || 20,
                                },
                              },
                            })}
                          className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                          step='5'
                          min='1'
                        />
                        <span className='text-sm text-muted-foreground'>pts</span>
                      </>
                    )}
                  </div>

                  <p className='text-[11px] text-muted-foreground/70 font-semibold uppercase tracking-widest mt-3'>
                    Price Obstacles
                  </p>
                  {/* Opposing Zone Wall */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.opposing_zone_wall?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            opposing_zone_wall: {
                              ...editedSettings.qualification?.gates?.opposing_zone_wall,
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>
                      Opposing Zone Wall
                    </span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>Opposing Zone Wall Gate</p>
                          <p>
                            Blocks when a healthy opposing FVG zone sits near price. Bullish trades
                            check supply zones above; bearish check demand zones below. Zone health
                            (0–1) decays as 5m bars penetrate it. Starting HP = min(zone_depth /
                            5pts × 100, 200). Filled zones ignored.
                          </p>
                          <p className='mt-1 text-blue-200'>
                            Settings: min_health (default 0.5), max_distance in pts (default 30).
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>

                    {editedSettings.qualification?.gates?.opposing_zone_wall?.enabled && (
                      <>
                        <span className='text-sm text-muted-foreground'>Min health</span>
                        <input
                          type='number'
                          value={editedSettings.qualification?.gates?.opposing_zone_wall?.min_health
                            ?? 0.5}
                          onChange={(e) =>
                            updateQualification({
                              gates: {
                                ...editedSettings.qualification?.gates,
                                opposing_zone_wall: {
                                  ...editedSettings.qualification?.gates?.opposing_zone_wall,
                                  enabled: true,
                                  min_health: parseFloat(e.target.value) || 0.5,
                                },
                              },
                            })}
                          className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                          step='0.1'
                          min='0'
                          max='1'
                        />
                        <span className='text-sm text-muted-foreground'>Max distance</span>
                        <input
                          type='number'
                          value={editedSettings.qualification?.gates?.opposing_zone_wall
                            ?.max_distance
                            ?? 30}
                          onChange={(e) =>
                            updateQualification({
                              gates: {
                                ...editedSettings.qualification?.gates,
                                opposing_zone_wall: {
                                  ...editedSettings.qualification?.gates?.opposing_zone_wall,
                                  enabled: true,
                                  max_distance: parseFloat(e.target.value) || 30,
                                },
                              },
                            })}
                          className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                          step='5'
                          min='0'
                        />
                        <span className='text-sm text-muted-foreground'>pts</span>
                      </>
                    )}
                  </div>

                  {/* Level Congestion */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.level_congestion?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            level_congestion: {
                              ...editedSettings.qualification?.gates?.level_congestion,
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-white w-40'>
                      Level Congestion
                    </span>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>Level Congestion Gate</p>
                          <p>
                            Blocks trades when significant structural levels sit ahead. Uses a
                            4-tier system: Daily MAs (Tier 1), prior RTH high/low &amp; settlement
                            (Tier 2), other structural levels &amp; anchored VWAPs (Tier 3), daily
                            VWAP (Tier 4).
                          </p>
                          <p className='mt-1'>
                            Blocks if any Tier 1/2 level is within 10 pts opposing, or if 2+ Tier
                            3/4 levels cluster within 5 pts of each other with cluster center within
                            10 pts.
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  </div>
                </div>
              </Section>

              {/* Entry Settings */}
              <Section title='Entry Settings'>
                <div className='space-y-4'>
                  {/* Trade Alerts */}
                  <div className='space-y-[21px]'>
                    <Label className='text-sm font-medium'>Trade Alerts</Label>
                    <p className='text-xs text-muted-foreground mt-[5px]'>
                      Only enabled trade alerts matching the position ticker will be processed.
                    </p>
                    <p className='text-xs text-muted-foreground'>
                      With Max Open Positions = 1, multiple alert types compete for the same slot.
                      It's often better to enable only one type at a time.
                    </p>

                    {/* Alert type checkboxes with inline window editors */}
                    {([
                      ['rev', 'Reversals (REV)'],
                      ['mac', '5m 8 EMA Cross (MAC)'],
                      ['orb', 'Opening Range Breakout (ORB)'],
                      ['hls', 'Prior RTH High/Low Scalp (HLS)'],
                      ['fvgrev', 'FVG Reversal (FVGREV)'],
                      ['fvgmo', 'FVG Momentum (FVGMO)'],
                    ] as const).map(([key, label]) => {
                      const windows = getWindows(key)
                      return (
                        <div key={key} className='space-y-1'>
                          <div className='flex items-center gap-[14px] text-sm'>
                            <input
                              type='checkbox'
                              checked={getAlertTypeEnabled(key)}
                              onChange={(e) => updateAlertType(key, e.target.checked)}
                              className='h-4 w-4'
                            />
                            <span>{label}</span>
                            {windows.length < 6 && (
                              <button
                                type='button'
                                onClick={() => addWindow(key)}
                                className='text-xs text-blue-400 hover:text-blue-300 flex items-center gap-0.5'
                              >
                                <Plus size={12} />
                                Window
                              </button>
                            )}
                          </div>
                          {windows.map((w, i) => (
                            <div key={i} className='flex items-center gap-2 ml-8 text-sm'>
                              <input
                                type='checkbox'
                                checked={w.enabled ?? true}
                                onChange={(e) =>
                                  updateWindow(key, i, { enabled: e.target.checked })}
                                className='h-3.5 w-3.5'
                                title='Enable/disable this window'
                              />
                              <input
                                type='time'
                                value={w.start}
                                onChange={(e) =>
                                  updateWindow(key, i, { start: e.target.value })}
                                className='px-1.5 py-0.5 border rounded bg-background text-xs w-[90px]'
                              />
                              <span className='text-muted-foreground text-xs'>to</span>
                              <input
                                type='time'
                                value={w.end}
                                onChange={(e) => updateWindow(key, i, { end: e.target.value })}
                                className='px-1.5 py-0.5 border rounded bg-background text-xs w-[90px]'
                              />
                              <span className='text-muted-foreground text-xs'>PT</span>
                              <input
                                type='text'
                                value={w.label ?? ''}
                                onChange={(e) =>
                                  updateWindow(key, i, { label: e.target.value || undefined })}
                                placeholder='Label'
                                className='px-1.5 py-0.5 border rounded bg-background text-xs w-[360px]'
                              />
                              <button
                                type='button'
                                onClick={() => removeWindow(key, i)}
                                className='text-red-500 hover:text-red-400'
                              >
                                <X size={12} />
                              </button>
                            </div>
                          ))}
                        </div>
                      )
                    })}
                  </div>
                </div>
              </Section>

              {/* Exit Settings */}
              <Section title='Exit Settings'>
                <div className='space-y-2'>
                  <div
                    className='flex items-center gap-2'
                    title='When enabled, direction changes only close trades from the same source (e.g., REV only closes REV/REVM, not FVGREV). Disable to close all opposite-direction trades.'
                  >
                    <input
                      type='checkbox'
                      id='only_close_rev_on_dir_change'
                      checked={editedSettings.management.only_close_rev_on_dir_change ?? true}
                      onChange={(e) =>
                        updateManagement({ only_close_rev_on_dir_change: e.target.checked })}
                      className='h-4 w-4'
                    />
                    <Label htmlFor='only_close_rev_on_dir_change'>
                      Only close same-source trades on direction changes
                    </Label>
                  </div>

                  {/* Stop Loss - points against trade (always positive) */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.management.exit_settings?.stop_loss_points != null}
                      onChange={(e) =>
                        updateManagement({
                          exit_settings: {
                            ...editedSettings.management.exit_settings,
                            stop_loss_points: e.target.checked ? 10 : undefined,
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-red-600 w-24'>Stop Loss</span>

                    {editedSettings.management.exit_settings?.stop_loss_points != null && (
                      <>
                        <input
                          type='number'
                          value={editedSettings.management.exit_settings?.stop_loss_points ?? 10}
                          onChange={(e) =>
                            updateManagement({
                              exit_settings: {
                                ...editedSettings.management.exit_settings,
                                stop_loss_points: parseFloat(e.target.value) || 10,
                              },
                            })}
                          className='w-20 px-2 py-1.5 border rounded bg-background text-sm'
                          step='1'
                          min='0'
                        />
                        <span className='text-sm text-muted-foreground'>pts against trade</span>
                      </>
                    )}
                  </div>

                  {/* Loss of EMA */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.management.exit_settings?.ema_exit?.enabled ?? false}
                      onChange={(e) =>
                        updateManagement({
                          exit_settings: {
                            ...editedSettings.management.exit_settings,
                            ema_exit: {
                              ...editedSettings.management.exit_settings?.ema_exit,
                              enabled: e.target.checked,
                              timeframe: '5m',
                              period: editedSettings.management.exit_settings?.ema_exit?.period
                                ?? 8,
                              reclaim_minutes:
                                editedSettings.management.exit_settings?.ema_exit?.reclaim_minutes
                                  ?? 10,
                              loss_buffer_points: editedSettings.management.exit_settings?.ema_exit
                                ?.loss_buffer_points
                                ?? 3.0,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <span className='text-sm font-medium text-cyan-600 w-24'>Loss of EMA</span>

                    {editedSettings.management.exit_settings?.ema_exit?.enabled && (
                      <div className='flex items-center gap-3 text-sm'>
                        <label className='flex items-center gap-1.5 cursor-pointer'>
                          <input
                            type='radio'
                            name='ema_period'
                            checked={(editedSettings.management.exit_settings?.ema_exit?.period
                              ?? 8) === 8}
                            onChange={() =>
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  ema_exit: {
                                    ...editedSettings.management.exit_settings?.ema_exit,
                                    enabled: true,
                                    timeframe: '5m',
                                    period: 8,
                                  },
                                },
                              })}
                            className='h-3.5 w-3.5'
                          />
                          <span className='text-muted-foreground'>5m 8 EMA</span>
                        </label>
                        <label className='flex items-center gap-1.5 cursor-pointer'>
                          <input
                            type='radio'
                            name='ema_period'
                            checked={editedSettings.management.exit_settings?.ema_exit?.period
                              === 21}
                            onChange={() =>
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  ema_exit: {
                                    ...editedSettings.management.exit_settings?.ema_exit,
                                    enabled: true,
                                    timeframe: '5m',
                                    period: 21,
                                  },
                                },
                              })}
                            className='h-3.5 w-3.5'
                          />
                          <span className='text-muted-foreground'>5m 21 EMA</span>
                        </label>
                      </div>
                    )}
                  </div>

                  {/* Take Profit (unified: key level + remainder + tighter stop) */}
                  <div>
                    <div className='flex items-center gap-3 mb-2'>
                      <input
                        type='checkbox'
                        checked={editedSettings.management.exit_settings?.take_profit != null}
                        onChange={(e) =>
                          updateManagement({
                            exit_settings: {
                              ...editedSettings.management.exit_settings,
                              take_profit: e.target.checked
                                ? {
                                  min_level_distance_points: editedSettings.management.exit_settings
                                    ?.take_profit?.min_level_distance_points ?? 20,
                                  key_level: editedSettings.management.exit_settings?.take_profit
                                    ?.key_level ?? { enabled: true, quantity: 1 },
                                  remainder: editedSettings.management.exit_settings?.take_profit
                                    ?.remainder ?? { enabled: true, points: 40 },
                                  tighter_stop: editedSettings.management.exit_settings?.take_profit
                                    ?.tighter_stop
                                    ?? { enabled: true, stop_points: 5, trigger_points: 15 },
                                }
                                : undefined,
                            },
                          })}
                        className='h-4 w-4'
                      />
                      <span className='text-sm font-medium text-green-600 w-24'>Take Profit</span>
                    </div>

                    {editedSettings.management.exit_settings?.take_profit != null && (
                      <div className='ml-7 space-y-2'>
                        {/* Min level distance */}
                        <div className='flex items-center gap-2'>
                          <span className='text-sm text-muted-foreground'>
                            Consider levels at least
                          </span>
                          <input
                            type='number'
                            min='1'
                            step='1'
                            value={editedSettings.management.exit_settings.take_profit
                              .min_level_distance_points ?? 20}
                            onChange={(e) => {
                              const val = Math.max(1, parseFloat(e.target.value) || 20)
                              const tp = editedSettings.management.exit_settings!.take_profit!
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  take_profit: {
                                    ...tp,
                                    min_level_distance_points: val,
                                  },
                                },
                              })
                            }}
                            className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                          />
                          <span className='text-sm text-muted-foreground'>pts away</span>
                        </div>

                        {/* Key Level */}
                        <div className='flex items-center gap-2'>
                          <input
                            type='checkbox'
                            checked={editedSettings.management.exit_settings.take_profit.key_level
                              ?.enabled ?? false}
                            onChange={(e) => {
                              const tp = editedSettings.management.exit_settings!.take_profit!
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  take_profit: {
                                    ...tp,
                                    key_level: {
                                      enabled: e.target.checked,
                                      quantity: tp.key_level?.quantity ?? 1,
                                    },
                                  },
                                },
                              })
                            }}
                            className='h-4 w-4'
                          />
                          {editedSettings.management.exit_settings.take_profit.key_level?.enabled
                            ? (
                              <>
                                <span className='text-sm text-muted-foreground'>Sell</span>
                                <input
                                  type='number'
                                  min='1'
                                  value={editedSettings.management.exit_settings.take_profit
                                    .key_level?.quantity ?? 1}
                                  onChange={(e) => {
                                    const qty = Math.max(1, parseInt(e.target.value) || 1)
                                    const tp = editedSettings.management.exit_settings!.take_profit!
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        take_profit: {
                                          ...tp,
                                          key_level: {
                                            enabled: true,
                                            quantity: qty,
                                          },
                                        },
                                      },
                                    })
                                  }}
                                  className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                                />
                                <span className='text-sm text-muted-foreground'>
                                  at key level(s)
                                </span>
                              </>
                            )
                            : (
                              <span className='text-sm text-muted-foreground/50'>
                                Sell partial at nearest structural level
                              </span>
                            )}
                        </div>

                        {/* Remainder */}
                        <div className='flex items-center gap-2'>
                          <input
                            type='checkbox'
                            checked={editedSettings.management.exit_settings.take_profit.remainder
                              ?.enabled ?? false}
                            onChange={(e) => {
                              const tp = editedSettings.management.exit_settings!.take_profit!
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  take_profit: {
                                    ...tp,
                                    remainder: {
                                      enabled: e.target.checked,
                                      points: tp.remainder?.points ?? 40,
                                    },
                                  },
                                },
                              })
                            }}
                            className='h-4 w-4'
                          />
                          {editedSettings.management.exit_settings.take_profit.remainder?.enabled
                            ? (
                              <>
                                <span className='text-sm text-muted-foreground'>
                                  Sell remainder at
                                </span>
                                <input
                                  type='number'
                                  min='1'
                                  step='1'
                                  value={editedSettings.management.exit_settings.take_profit
                                    .remainder?.points ?? 40}
                                  onChange={(e) => {
                                    const pts = Math.max(1, parseFloat(e.target.value) || 40)
                                    const tp = editedSettings.management.exit_settings!.take_profit!
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        take_profit: {
                                          ...tp,
                                          remainder: {
                                            enabled: true,
                                            points: pts,
                                          },
                                        },
                                      },
                                    })
                                  }}
                                  className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                                />
                                <span className='text-sm text-muted-foreground'>pts from open</span>
                              </>
                            )
                            : (
                              <span className='text-sm text-muted-foreground/50'>
                                Close remaining position at fixed profit target
                              </span>
                            )}
                        </div>

                        {/* Tighter Stop */}
                        <div className='flex items-center gap-2'>
                          <input
                            type='checkbox'
                            checked={editedSettings.management.exit_settings.take_profit
                              .tighter_stop?.enabled ?? false}
                            onChange={(e) => {
                              const tp = editedSettings.management.exit_settings!.take_profit!
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  take_profit: {
                                    ...tp,
                                    tighter_stop: {
                                      enabled: e.target.checked,
                                      stop_points: tp.tighter_stop?.stop_points ?? 5,
                                      trigger_points: tp.tighter_stop?.trigger_points ?? 15,
                                    },
                                  },
                                },
                              })
                            }}
                            className='h-4 w-4'
                          />
                          {editedSettings.management.exit_settings.take_profit.tighter_stop?.enabled
                            ? (
                              <>
                                <span className='text-sm text-muted-foreground'>Move stop to</span>
                                <input
                                  type='number'
                                  min='0'
                                  step='1'
                                  value={editedSettings.management.exit_settings.take_profit
                                    .tighter_stop?.stop_points ?? 5}
                                  onChange={(e) => {
                                    const val = Math.max(0, parseFloat(e.target.value) || 5)
                                    const tp = editedSettings.management.exit_settings!.take_profit!
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        take_profit: {
                                          ...tp,
                                          tighter_stop: {
                                            ...tp.tighter_stop!,
                                            stop_points: val,
                                          },
                                        },
                                      },
                                    })
                                  }}
                                  className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                                />
                                <span className='text-sm text-muted-foreground'>pts at</span>
                                <input
                                  type='number'
                                  min='1'
                                  step='1'
                                  value={editedSettings.management.exit_settings.take_profit
                                    .tighter_stop?.trigger_points ?? 15}
                                  onChange={(e) => {
                                    const val = Math.max(1, parseFloat(e.target.value) || 15)
                                    const tp = editedSettings.management.exit_settings!.take_profit!
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        take_profit: {
                                          ...tp,
                                          tighter_stop: {
                                            ...tp.tighter_stop!,
                                            trigger_points: val,
                                          },
                                        },
                                      },
                                    })
                                  }}
                                  className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                                />
                                <span className='text-sm text-muted-foreground'>pts profit</span>
                              </>
                            )
                            : (
                              <span className='text-sm text-muted-foreground/50'>
                                Tighten stop loss after reaching profit threshold
                              </span>
                            )}
                        </div>

                        {/* Validation: key_level.quantity must be < position.quantity when remainder enabled */}
                        {(() => {
                          const tp = editedSettings.management.exit_settings.take_profit
                          const posQty = editedSettings.position?.quantity || 1
                          if (
                            tp.key_level?.enabled && tp.remainder?.enabled
                            && (tp.key_level.quantity ?? 1) >= posQty
                          ) {
                            return (
                              <div className='text-xs text-red-500 font-medium'>
                                Key level quantity must be less than position size (
                                {tp.key_level.quantity} {'>='} {posQty})
                              </div>
                            )
                          }
                          return null
                        })()}
                      </div>
                    )}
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
function Section(
  { title, action, children }: {
    title: string
    action?: React.ReactNode
    children: React.ReactNode
  },
) {
  return (
    <div className='space-y-4'>
      <div className='flex items-center gap-3'>
        <h3 className='text-lg font-semibold'>{title}</h3>
        {action}
      </div>
      {children}
    </div>
  )
}

function Label(
  { children, className = '', htmlFor }: {
    children: React.ReactNode
    className?: string
    htmlFor?: string
  },
) {
  return (
    <label htmlFor={htmlFor} className={`text-sm text-muted-foreground ${className}`}>
      {children}
    </label>
  )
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
