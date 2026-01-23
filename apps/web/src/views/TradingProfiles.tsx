import { useState, useEffect, useCallback } from 'react'
import { api } from '@/api/client'
import type { TradingProfile, TradingProfileSettings, RestrictionCriterion, ExitSettings, ExitCondition, InstrumentType } from '@/api/types'
import { useSystemStore } from '@/stores/useSystemStore'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Copy, Trash2, Play, Plus, X, Check } from 'lucide-react'
import { toast } from 'sonner'

// Supported tickers for position and alert watching
const ALLOWED_TICKERS = ['SPX', 'MES1']

// Helper to derive instrument type from ticker
function getInstrumentTypeFromTicker(ticker: string): InstrumentType {
  if (ticker === 'MES1' || ticker === 'MNQ1') return 'future'
  return 'stock'  // SPX, SPY, QQQ, etc.
}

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
  }, [])

  const selectProfile = (profile: TradingProfile) => {
    setSelectedProfile(profile)
    const settings = JSON.parse(JSON.stringify(profile.settings))

    // Auto-migrate unsupported tickers to SPX
    let migrated = false

    if (settings.position?.ticker && !ALLOWED_TICKERS.includes(settings.position.ticker)) {
      settings.position.ticker = 'SPX'
      settings.position.instrument_type = 'stock'
      migrated = true
    }
    // Also migrate exit_settings watch_ticker
    if (settings.management?.exit_settings?.stop_loss?.watch_ticker &&
        !ALLOWED_TICKERS.includes(settings.management.exit_settings.stop_loss.watch_ticker)) {
      settings.management.exit_settings.stop_loss.watch_ticker = 'SPX'
      migrated = true
    }

    // Migrate legacy breakeven settings (trigger_pct/lock_pct -> trigger_type/trigger_value)
    const breakeven = settings.management?.exit_settings?.breakeven
    if (breakeven?.enabled && breakeven?.trigger_pct !== undefined && breakeven?.trigger_type === undefined) {
      settings.management.exit_settings.breakeven = {
        enabled: true,
        trigger_type: 'percentage',
        trigger_value: breakeven.trigger_pct,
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

    try {
      const settingsToSave = {
        ...editedSettings,
        management: {
          ...editedSettings.management,
          restrictions,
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
      const newProfile = await api.duplicateTradingProfile(duplicateSource, { new_name: duplicateName.trim() })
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
      <div className="flex items-center justify-center h-64">
        <div className="text-muted-foreground">Loading profiles...</div>
      </div>
    )
  }

  const currentTicker = editedSettings?.position?.ticker || 'SPX'

  // Helper to get alert type enabled state (handles both old bool and new object format)
  const getAlertTypeEnabled = (alertType: string, defaultEnabled: boolean = true): boolean => {
    const config = editedSettings.qualification.alert_types?.[alertType as keyof typeof editedSettings.qualification.alert_types]
    if (config === undefined) return defaultEnabled
    if (typeof config === 'boolean') return config
    return config?.enabled ?? defaultEnabled
  }

  // Helper to get alert type ticker (handles both old bool and new object format)
  const getAlertTypeTicker = (alertType: string): string => {
    const config = editedSettings.qualification.alert_types?.[alertType as keyof typeof editedSettings.qualification.alert_types]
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
    <div className="flex gap-6 h-full">
      {/* Left Column - Profile List */}
      <div className="w-72 flex-shrink-0 space-y-2">
        <h2 className="text-lg font-semibold mb-4">Profiles</h2>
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
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span className="font-medium">{profile.name}</span>
                {profile.is_active && (
                  <Badge className="bg-green-600 text-xs">Active</Badge>
                )}
                {profile.is_system && (
                  <Badge variant="secondary" className="text-xs">System</Badge>
                )}
              </div>
            </div>
            <div className="flex items-center gap-1 mt-2">
              {!profile.is_active && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={(e) => {
                    e.stopPropagation()
                    handleActivate(profile.name)
                  }}
                  className="h-7 px-2 text-green-600 hover:text-green-700 hover:bg-green-500/10"
                >
                  <Play size={12} className="mr-1" />
                  Activate
                </Button>
              )}
              <Button
                size="sm"
                variant="ghost"
                onClick={(e) => {
                  e.stopPropagation()
                  setDuplicateSource(profile.name)
                  setDuplicateName(`${profile.name} (Copy)`)
                  setDuplicateDialogOpen(true)
                }}
                className="h-7 px-2"
              >
                <Copy size={12} />
              </Button>
              {profile.name.toUpperCase() !== 'DEFAULT' && !profile.is_active && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={(e) => {
                    e.stopPropagation()
                    setDeleteTarget(profile.name)
                    setDeleteDialogOpen(true)
                  }}
                  className="h-7 px-2 text-red-600 hover:text-red-700 hover:bg-red-500/10"
                >
                  <Trash2 size={12} />
                </Button>
              )}
            </div>
          </Card>
        ))}
      </div>

      {/* Right Column - Edit Form */}
      <div className="flex-1 overflow-y-auto">
        {selectedProfile && editedSettings ? (
          <div className="space-y-6">
            {/* Header */}
            <div className="flex items-center justify-between sticky top-0 bg-background pb-4 border-b">
              <div>
                <h2 className="text-2xl font-bold">{selectedProfile.name}</h2>
                {selectedProfile.description && (
                  <p className="text-sm text-muted-foreground">{selectedProfile.description}</p>
                )}
              </div>
              <Button
                onClick={handleSave}
                disabled={!hasChanges}
                className="bg-blue-600 hover:bg-blue-700"
              >
                <Check size={16} className="mr-1" />
                Save
              </Button>
            </div>

            {/* Position Settings */}
            <Section title="Position">
              <div className="flex items-end gap-3">
                <div className="flex flex-col">
                  <Label>Ticker</Label>
                  <select
                    value={currentTicker}
                    onChange={(e) => {
                      const ticker = e.target.value
                      updateSettings({
                        position: {
                          ticker,
                          instrument_type: getInstrumentTypeFromTicker(ticker),
                          quantity: editedSettings.position?.quantity || 1,
                        },
                      })
                    }}
                    className="w-24 px-2 py-1 border rounded-md bg-background text-sm"
                  >
                    {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                  </select>
                </div>
                <span className="text-2xl text-muted-foreground self-center mt-5">×</span>
                <div className="flex flex-col">
                  <Label>Qty</Label>
                  <input
                    type="number"
                    value={editedSettings.position?.quantity || 1}
                    onChange={(e) =>
                      updateSettings({
                        position: {
                          ...editedSettings.position!,
                          ticker: currentTicker,
                          instrument_type: getInstrumentTypeFromTicker(currentTicker),
                          quantity: parseInt(e.target.value) || 1,
                        },
                      })
                    }
                    className="w-16 px-2 py-1 border rounded-md bg-background text-sm"
                    min={1}
                    max={100}
                  />
                </div>
                <div className="flex flex-col">
                  <Label>Max Open</Label>
                  <input
                    type="number"
                    value={editedSettings.management.max_open_trades || 3}
                    onChange={(e) =>
                      updateManagement({ max_open_trades: parseInt(e.target.value) || 3 })
                    }
                    className="w-16 px-2 py-1 border rounded-md bg-background text-sm"
                    min={1}
                    max={10}
                  />
                </div>
              </div>
            </Section>

            {/* Auto-Trade Restrictions (above Entry Settings per Part C) */}
            <Section title="Auto-Trade Restrictions">
              <div className="space-y-2">
                <div className="flex items-center justify-between mb-2">
                  <span className="text-sm text-muted-foreground">
                    When restrictions are not met, trades require manual approval
                  </span>
                  <Button size="sm" variant="outline" onClick={addRestriction}>
                    <Plus size={14} className="mr-1" />
                    Add
                  </Button>
                </div>
                {restrictions.length === 0 ? (
                  <div className="text-sm text-muted-foreground italic">
                    No restrictions. All qualified trades auto-execute.
                  </div>
                ) : (
                  <div className="space-y-2">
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
            <Section title="Entry Settings">
              <div className="space-y-4">
                {/* Trade Alerts - each on its own row with ticker dropdown */}
                <div className="space-y-2">
                  <Label className="text-sm font-medium">Trade Alerts</Label>

                  {/* Reversals */}
                  <div className="flex items-center gap-3 ml-4">
                    <label className="flex items-center gap-2 text-sm w-52">
                      <input
                        type="checkbox"
                        checked={getAlertTypeEnabled('reversals', true)}
                        onChange={(e) => updateAlertType('reversals', e.target.checked, getAlertTypeTicker('reversals'))}
                        className="h-3.5 w-3.5"
                      />
                      Reversals (REV)
                    </label>
                    <span className="text-sm text-muted-foreground">for</span>
                    <select
                      value={getAlertTypeTicker('reversals')}
                      onChange={(e) => updateAlertType('reversals', getAlertTypeEnabled('reversals'), e.target.value)}
                      disabled={!getAlertTypeEnabled('reversals', true)}
                      className="px-2 py-1 border rounded bg-background text-sm disabled:opacity-50"
                    >
                      {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                    </select>
                  </div>

                  {/* 5m 8 EMA Cross (death_cross + golden_cross) */}
                  <div className="flex items-center gap-3 ml-4">
                    <label className="flex items-center gap-2 text-sm w-52">
                      <input
                        type="checkbox"
                        checked={getAlertTypeEnabled('death_cross', true) && getAlertTypeEnabled('golden_cross', true)}
                        onChange={(e) => updateMACAlertType(e.target.checked, getAlertTypeTicker('death_cross'))}
                        className="h-3.5 w-3.5"
                      />
                      5m 8 EMA Cross (MAC)
                    </label>
                    <span className="text-sm text-muted-foreground">for</span>
                    <select
                      value={getAlertTypeTicker('death_cross')}
                      onChange={(e) => updateMACAlertType(getAlertTypeEnabled('death_cross'), e.target.value)}
                      disabled={!getAlertTypeEnabled('death_cross', true)}
                      className="px-2 py-1 border rounded bg-background text-sm disabled:opacity-50"
                    >
                      {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                    </select>
                  </div>

                  {/* ORB (not implemented yet) */}
                  <div className="flex items-center gap-3 ml-4">
                    <label className="flex items-center gap-2 text-sm w-52">
                      <input
                        type="checkbox"
                        checked={getAlertTypeEnabled('orb', false)}
                        onChange={(e) => updateAlertType('orb', e.target.checked, getAlertTypeTicker('orb'))}
                        className="h-3.5 w-3.5"
                        disabled
                      />
                      <span className="text-muted-foreground">Opening Range Breakout (ORB)</span>
                    </label>
                    <span className="text-sm text-muted-foreground">for</span>
                    <select
                      value={getAlertTypeTicker('orb')}
                      onChange={(e) => updateAlertType('orb', getAlertTypeEnabled('orb'), e.target.value)}
                      disabled
                      className="px-2 py-1 border rounded bg-background text-sm disabled:opacity-50"
                    >
                      {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
                    </select>
                    <span className="text-xs text-muted-foreground italic">(coming soon)</span>
                  </div>
                </div>

                {/* Min Confidence with helper text (Part C) */}
                <div className="flex items-center gap-4">
                  <Label className="w-32">Min Confidence</Label>
                  <input
                    type="number"
                    value={editedSettings.qualification.min_confidence}
                    onChange={(e) =>
                      updateQualification({ min_confidence: parseInt(e.target.value) || 0 })
                    }
                    className="w-16 px-2 py-1 border rounded-md bg-background text-sm"
                    min={0}
                    max={100}
                  />
                  <span className="text-sm text-muted-foreground">
                    Minimum confidence score to qualify for a trade
                  </span>
                </div>
              </div>
            </Section>

            {/* Exit Settings */}
            <Section title="Exit Settings">
              <div className="space-y-3">
                {/* Stop Loss */}
                <UnifiedExitConditionEditor
                  label="Stop Loss"
                  labelColor="text-red-600"
                  condition={editedSettings.management.exit_settings?.stop_loss}
                  onChange={(c) =>
                    updateManagement({
                      exit_settings: {
                        ...editedSettings.management.exit_settings,
                        stop_loss: c,
                      },
                    })
                  }
                  defaultPoints={-15}
                  showPctFromEntry
                />

                {/* Trailing Stop (immediately below Stop Loss, no border) */}
                <div className="flex items-center gap-3 py-2">
                  <input
                    type="checkbox"
                    checked={editedSettings.management.exit_settings?.trailing?.enabled ?? false}
                    onChange={(e) =>
                      updateManagement({
                        exit_settings: {
                          ...editedSettings.management.exit_settings,
                          trailing: {
                            ...editedSettings.management.exit_settings?.trailing,
                            enabled: e.target.checked,
                            trigger_pct: editedSettings.management.exit_settings?.trailing?.trigger_pct ?? 30,
                            trail_pct: editedSettings.management.exit_settings?.trailing?.trail_pct ?? 15,
                          },
                        },
                      })
                    }
                    className="h-4 w-4"
                  />
                  <span className="text-sm font-medium text-purple-600 w-24">Trailing Stop</span>

                  {editedSettings.management.exit_settings?.trailing?.enabled && (
                    <>
                      <span className="text-sm text-muted-foreground">Trigger at</span>
                      <input
                        type="number"
                        value={editedSettings.management.exit_settings?.trailing?.trigger_pct ?? 30}
                        onChange={(e) =>
                          updateManagement({
                            exit_settings: {
                              ...editedSettings.management.exit_settings,
                              trailing: {
                                ...editedSettings.management.exit_settings?.trailing,
                                enabled: true,
                                trigger_pct: parseFloat(e.target.value) || 30,
                                trail_pct: editedSettings.management.exit_settings?.trailing?.trail_pct ?? 15,
                              },
                            },
                          })
                        }
                        className="w-16 px-2 py-1.5 border rounded bg-background text-sm"
                        step="5"
                      />
                      <span className="text-sm text-muted-foreground w-8 -mr-[7px]">%</span>
                      <span className="text-sm text-muted-foreground">Trail by</span>
                      <input
                        type="number"
                        value={editedSettings.management.exit_settings?.trailing?.trail_pct ?? 15}
                        onChange={(e) =>
                          updateManagement({
                            exit_settings: {
                              ...editedSettings.management.exit_settings,
                              trailing: {
                                ...editedSettings.management.exit_settings?.trailing,
                                enabled: true,
                                trigger_pct: editedSettings.management.exit_settings?.trailing?.trigger_pct ?? 30,
                                trail_pct: parseFloat(e.target.value) || 15,
                              },
                            },
                          })
                        }
                        className="w-16 px-2 py-1.5 border rounded bg-background text-sm"
                        step="5"
                      />
                      <span className="text-sm text-muted-foreground w-8">%</span>
                    </>
                  )}
                </div>

                {/* Breakeven */}
                <div className="flex items-center gap-3 py-2">
                  <input
                    type="checkbox"
                    checked={editedSettings.management.exit_settings?.breakeven?.enabled ?? false}
                    onChange={(e) =>
                      updateManagement({
                        exit_settings: {
                          ...editedSettings.management.exit_settings,
                          breakeven: e.target.checked
                            ? {
                                enabled: true,
                                trigger_type: editedSettings.management.exit_settings?.breakeven?.trigger_type ?? 'points',
                                trigger_value: editedSettings.management.exit_settings?.breakeven?.trigger_value ?? 10,
                              }
                            : undefined,
                        },
                      })
                    }
                    className="h-4 w-4"
                  />
                  <span className="text-sm font-medium text-amber-600 w-24">Breakeven</span>

                  {editedSettings.management.exit_settings?.breakeven?.enabled && (
                    <>
                      <select
                        value={editedSettings.management.exit_settings?.breakeven?.trigger_type ?? 'points'}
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
                          })
                        }
                        className="px-2 py-1.5 border rounded bg-background text-sm"
                      >
                        <option value="points">Points from Entry</option>
                        <option value="percentage">Percentage Gain</option>
                      </select>
                      <input
                        type="number"
                        value={editedSettings.management.exit_settings?.breakeven?.trigger_value ?? 10}
                        onChange={(e) =>
                          updateManagement({
                            exit_settings: {
                              ...editedSettings.management.exit_settings,
                              breakeven: {
                                enabled: true,
                                trigger_type: editedSettings.management.exit_settings?.breakeven?.trigger_type ?? 'points',
                                trigger_value: parseFloat(e.target.value) || 10,
                              },
                            },
                          })
                        }
                        className="w-20 px-2 py-1.5 border rounded bg-background text-sm"
                        step={editedSettings.management.exit_settings?.breakeven?.trigger_type === 'percentage' ? '5' : '1'}
                      />
                      <span className="text-sm text-muted-foreground w-8">
                        {editedSettings.management.exit_settings?.breakeven?.trigger_type === 'percentage' ? '%' : 'pts'}
                      </span>
                    </>
                  )}
                </div>

                {/* Take Profit */}
                <UnifiedExitConditionEditor
                  label="Take Profit"
                  labelColor="text-green-600"
                  condition={editedSettings.management.exit_settings?.take_profit}
                  onChange={(c) =>
                    updateManagement({
                      exit_settings: {
                        ...editedSettings.management.exit_settings,
                        take_profit: c,
                      },
                    })
                  }
                  defaultPoints={20}
                  showPctFromEntry
                />

                {/* Loss of 5m 8 EMA */}
                <div className="flex items-center gap-3 py-2 border-t border-border/50 mt-2 pt-4">
                  <input
                    type="checkbox"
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
                      })
                    }
                    className="h-4 w-4"
                  />
                  <span className="text-sm font-medium text-cyan-600 w-24">EMA Exit</span>
                  <span className="text-sm text-muted-foreground">
                    Exit on loss of 5m 8 EMA
                  </span>
                </div>
              </div>
            </Section>
          </div>
        ) : (
          <div className="flex items-center justify-center h-64 text-muted-foreground">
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
          <div className="py-4">
            <label className="text-sm font-medium">New Profile Name</label>
            <input
              type="text"
              value={duplicateName}
              onChange={(e) => setDuplicateName(e.target.value)}
              className="w-full mt-2 px-2 py-1 border rounded-md bg-background text-sm"
              placeholder="Enter profile name"
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDuplicateDialogOpen(false)}>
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
            <Button variant="outline" onClick={() => setDeleteDialogOpen(false)}>
              Cancel
            </Button>
            <Button variant="destructive" onClick={handleDelete}>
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
    <div className="space-y-4">
      <h3 className="text-lg font-semibold">{title}</h3>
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
    <div className="flex items-center gap-2 p-2 border rounded-md bg-card">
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
        className="px-2 py-1 border rounded bg-background text-sm"
      >
        <option value="price">Price</option>
        <option value="time">Time</option>
      </select>

      {restriction.type === 'price' ? (
        <>
          <select
            value={restriction.ticker || 'SPX'}
            onChange={(e) => onUpdate({ ticker: e.target.value })}
            className="px-2 py-1 border rounded bg-background text-sm"
          >
            {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
          </select>
          <select
            value={restriction.operator}
            onChange={(e) => onUpdate({ operator: e.target.value as 'above' | 'below' })}
            className="px-2 py-1 border rounded bg-background text-sm"
          >
            <option value="above">above</option>
            <option value="below">below</option>
          </select>
          <input
            type="number"
            value={typeof restriction.value === 'number' ? restriction.value : 6000}
            onChange={(e) => onUpdate({ value: parseFloat(e.target.value) || 0 })}
            className="w-24 px-2 py-1 border rounded bg-background text-sm"
          />
        </>
      ) : (
        <>
          <span className="text-sm text-muted-foreground">Time</span>
          <select
            value={restriction.operator}
            onChange={(e) => onUpdate({ operator: e.target.value as 'after' | 'before' })}
            className="px-2 py-1 border rounded bg-background text-sm"
          >
            <option value="after">after</option>
            <option value="before">before</option>
          </select>
          <input
            type="time"
            value={typeof restriction.value === 'string' ? restriction.value : '09:00'}
            onChange={(e) => onUpdate({ value: e.target.value })}
            className="px-2 py-1 border rounded bg-background text-sm"
          />
          <span className="text-sm text-muted-foreground">PT</span>
        </>
      )}

      <Button
        size="sm"
        variant="ghost"
        onClick={onRemove}
        className="ml-auto text-red-500 hover:text-red-600 hover:bg-red-500/10"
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

function UnifiedExitConditionEditor({ label, labelColor, condition, onChange, defaultPoints, showPctFromEntry }: UnifiedExitConditionEditorProps) {
  const [enabled, setEnabled] = useState(!!condition)

  useEffect(() => {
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
      onChange({ ...condition, static_price: value, points_from_entry: undefined, pct_from_entry: undefined })
    } else if (targetType === 'pct_from_entry') {
      onChange({ ...condition, pct_from_entry: value, points_from_entry: undefined, static_price: undefined })
    } else {
      onChange({ ...condition, points_from_entry: value, static_price: undefined, pct_from_entry: undefined })
    }
  }

  const currentValue = targetType === 'static_price'
    ? condition?.static_price || 6000
    : targetType === 'pct_from_entry'
    ? condition?.pct_from_entry || (defaultPoints > 0 ? 50 : -30)
    : condition?.points_from_entry || defaultPoints

  return (
    <div className="flex items-center gap-3 py-2">
      <input
        type="checkbox"
        checked={enabled}
        onChange={(e) => handleToggle(e.target.checked)}
        className="h-4 w-4"
      />
      <span className={`text-sm font-medium w-24 ${labelColor}`}>{label}</span>

      {enabled && condition && (
        <>
          <select
            value={targetType}
            onChange={(e) => handleTypeChange(e.target.value)}
            className="px-2 py-1.5 border rounded bg-background text-sm"
          >
            <option value="points_from_entry">Points from Entry</option>
            {showPctFromEntry && <option value="pct_from_entry">% from Entry</option>}
            <option value="static_price">Static Price</option>
          </select>

          <input
            type="number"
            value={currentValue}
            onChange={(e) => handleValueChange(parseFloat(e.target.value) || 0)}
            className="w-24 px-2 py-1.5 border rounded bg-background text-sm"
            step={targetType === 'pct_from_entry' ? '5' : '0.5'}
          />

          <span className="text-sm text-muted-foreground w-8">
            {targetType === 'pct_from_entry' ? '%' : targetType === 'points_from_entry' ? 'pts' : ''}
          </span>
        </>
      )}
    </div>
  )
}

// Exit Condition Editor Component (legacy - kept for reference)
interface ExitConditionEditorProps {
  label: string
  labelColor: string
  condition?: ExitCondition
  onChange: (condition: ExitCondition | undefined) => void
  isBreakeven?: boolean
}

function ExitConditionEditor({ label, labelColor, condition, onChange, isBreakeven }: ExitConditionEditorProps) {
  const [enabled, setEnabled] = useState(!!condition)

  useEffect(() => {
    setEnabled(!!condition)
  }, [condition])

  const handleToggle = (checked: boolean) => {
    setEnabled(checked)
    if (checked && !condition) {
      onChange({
        watch_ticker: 'SPX',
        points_from_entry: isBreakeven ? 10 : label === 'Take Profit' ? 20 : -15,
      })
    } else if (!checked) {
      onChange(undefined)
    }
  }

  const updateField = <K extends keyof ExitCondition>(field: K, value: ExitCondition[K] | undefined) => {
    if (!condition) return
    const newCondition = { ...condition }
    if (value === undefined || value === '') {
      delete newCondition[field]
    } else {
      newCondition[field] = value
    }
    onChange(newCondition)
  }

  // Use != null to check for both null and undefined (API returns null for unused fields)
  const targetType = condition?.zone_type != null
    ? 'zone'
    : condition?.static_price != null
    ? 'static_price'
    : condition?.points_from_entry != null
    ? 'points_from_entry'
    : condition?.level_name != null
    ? 'level_name'
    : 'points_from_entry'

  const handleTargetTypeChange = (newType: string) => {
    if (!condition) return
    const newCondition: ExitCondition = { watch_ticker: condition.watch_ticker }
    if (condition.zone_above !== undefined) newCondition.zone_above = condition.zone_above
    if (condition.zone_below !== undefined) newCondition.zone_below = condition.zone_below
    if (condition.trigger_on) newCondition.trigger_on = condition.trigger_on

    switch (newType) {
      case 'static_price':
        newCondition.static_price = 6000
        break
      case 'points_from_entry':
        newCondition.points_from_entry = isBreakeven ? 10 : label === 'Take Profit' ? 20 : -15
        break
      case 'level_name':
        newCondition.level_name = 'prior_rth_low'
        break
      case 'zone':
        newCondition.zone_type = 'demand'
        newCondition.zone_entry_points = 5
        break
    }
    onChange(newCondition)
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => handleToggle(e.target.checked)}
          className="h-3.5 w-3.5"
        />
        <span className={`text-sm ${labelColor}`}>{label}</span>
      </div>

      {enabled && condition && (
        <div className="ml-6 space-y-2 p-2 border rounded-md bg-card/50 text-sm">
          <div className="flex items-center gap-2">
            <span className="text-muted-foreground w-16">Ticker</span>
            <select
              value={condition.watch_ticker}
              onChange={(e) => updateField('watch_ticker', e.target.value)}
              className="px-2 py-1 border rounded bg-background text-sm"
            >
              {ALLOWED_TICKERS.map(t => <option key={t} value={t}>{t}</option>)}
            </select>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-muted-foreground w-16">Type</span>
            <select
              value={targetType}
              onChange={(e) => handleTargetTypeChange(e.target.value)}
              className="px-2 py-1 border rounded bg-background text-sm"
            >
              <option value="points_from_entry">Points from Entry</option>
              <option value="static_price">Static Price</option>
              <option value="level_name">Level</option>
              <option value="zone">Zone</option>
            </select>
          </div>

          {targetType === 'static_price' && (
            <div className="flex items-center gap-2">
              <span className="text-muted-foreground w-16">Price</span>
              <input
                type="number"
                value={condition.static_price || 6000}
                onChange={(e) => updateField('static_price', parseFloat(e.target.value) || 6000)}
                className="w-24 px-2 py-1 border rounded bg-background text-sm"
                step="0.5"
              />
            </div>
          )}

          {targetType === 'points_from_entry' && (
            <div className="flex items-center gap-2">
              <span className="text-muted-foreground w-16">Points</span>
              <input
                type="number"
                value={condition.points_from_entry || 0}
                onChange={(e) => updateField('points_from_entry', parseFloat(e.target.value) || 0)}
                className="w-20 px-2 py-1 border rounded bg-background text-sm"
                step="0.5"
              />
            </div>
          )}

          {targetType === 'level_name' && (
            <div className="flex items-center gap-2">
              <span className="text-muted-foreground w-16">Level</span>
              <select
                value={condition.level_name || 'prior_rth_low'}
                onChange={(e) => updateField('level_name', e.target.value)}
                className="px-2 py-1 border rounded bg-background text-sm"
              >
                <optgroup label="Session">
                  <option value="prior_rth_high">Prior RTH High</option>
                  <option value="prior_rth_low">Prior RTH Low</option>
                  <option value="prior_close">Prior Close</option>
                </optgroup>
                <optgroup label="EMAs">
                  <option value="5m8EMA">5m 8 EMA</option>
                  <option value="5m21EMA">5m 21 EMA</option>
                  <option value="D8EMA">Daily 8 EMA</option>
                  <option value="D21EMA">Daily 21 EMA</option>
                </optgroup>
                <optgroup label="VWAPs">
                  <option value="dvw_2d">2-Day VWAP</option>
                  <option value="rvw_d">Rolling Daily VWAP</option>
                  <option value="rvw_w">Rolling Weekly VWAP</option>
                </optgroup>
              </select>
            </div>
          )}

          {targetType === 'zone' && (
            <>
              <div className="flex items-center gap-2">
                <span className="text-muted-foreground w-16">Zone</span>
                <select
                  value={condition.zone_type || 'demand'}
                  onChange={(e) => updateField('zone_type', e.target.value as 'demand' | 'supply')}
                  className="px-2 py-1 border rounded bg-background text-sm"
                >
                  <option value="demand">Demand</option>
                  <option value="supply">Supply</option>
                </select>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-muted-foreground w-16">Entry</span>
                <input
                  type="number"
                  value={condition.zone_entry_points ?? 5}
                  onChange={(e) => updateField('zone_entry_points', parseFloat(e.target.value) || 0)}
                  className="w-16 px-2 py-1 border rounded bg-background text-sm"
                />
                <span className="text-muted-foreground">pts into zone</span>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}
