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

// MAC default config — hardcoded strategy settings (not user-configurable)
// MAC trades run until loss of 1m 200 SMA or opposing MAC — no take profits.
const MAC_DEFAULT_EXIT_SETTINGS = {
  stop_loss: { initial: 20 },
  sma_exit: { enabled: true, period: 200, threshold_points: 5 },
}

const MAC_DEFAULT_CONFIG = {
  same_dir_policy: 'tp_continuation' as const,
  subordinate_to_fvgrev: true,
  allowed_windows: [{ start: '15:00', end: '06:30', label: 'ON Session', enabled: true }],
  exit_settings: MAC_DEFAULT_EXIT_SETTINGS,
}

const ALLOWED_TICKERS = ['MES', 'MNQ']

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

    let migrated = false

    if (settings.position?.ticker && !ALLOWED_TICKERS.includes(settings.position.ticker)) {
      settings.position.ticker = 'SPX'
      migrated = true
    }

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
      const ticker = profile.settings?.position?.ticker ?? null
      setActiveProfile(profile.name, restrictions.length > 0, ticker)
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to activate profile:', error)
      toast.error('Failed to activate profile')
    }
  }

  const handleSave = async () => {
    if (!selectedProfile || !editedSettings) return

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
        const ticker = updated.settings?.position?.ticker ?? null
        setActiveProfile(updated.name, restrictions.length > 0, ticker)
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

  const currentTicker = editedSettings.position?.ticker ?? 'MES' // Profiles always have a ticker; fallback is for new profiles only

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

  // MAC helpers
  const getMacConfig = () => {
    const config = editedSettings.qualification.alert_types?.mac
    if (!config || typeof config === 'boolean') return null
    return config
  }

  const getMacExitSettings = () => {
    const config = getMacConfig()
    return config?.exit_settings ?? MAC_DEFAULT_EXIT_SETTINGS
  }

  const updateMacExitSettings = (updates: Record<string, unknown>) => {
    const existing = editedSettings.qualification.alert_types?.mac
    const base = typeof existing === 'object' && existing !== null
      ? existing
      : { enabled: false, ...MAC_DEFAULT_CONFIG }
    const currentExit = (typeof existing === 'object' && existing?.exit_settings)
      || MAC_DEFAULT_EXIT_SETTINGS
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        mac: {
          ...base,
          ...MAC_DEFAULT_CONFIG,
          exit_settings: { ...currentExit, ...updates },
        },
      },
    })
  }

  // FVGREV helpers
  const getFvgrevConfig = () => {
    const config = editedSettings.qualification.alert_types?.fvgrev
    if (!config || typeof config === 'boolean') return null
    return config
  }

  const updateFvgrevConfig = (updates: Record<string, unknown>) => {
    const existing = editedSettings.qualification.alert_types?.fvgrev
    const base = typeof existing === 'object' && existing !== null
      ? existing
      : { enabled: false }
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        fvgrev: { ...base, ...updates },
      },
    })
  }

  // BBREV helpers
  const getBbrevConfig = () => {
    const config = editedSettings.qualification.alert_types?.bbrev
    if (!config || typeof config === 'boolean') return null
    return config
  }

  const updateBbrevConfig = (updates: Record<string, unknown>) => {
    const existing = editedSettings.qualification.alert_types?.bbrev
    const base = typeof existing === 'object' && existing !== null
      ? existing
      : {
        enabled: false,
        source: 'BBREV_CROSS',
        stop_initial: 30,
        tighter_trigger: 50,
        sma_exit_enabled: true,
      }
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        bbrev: { ...base, ...updates },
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
                ? '!border-blue-400 border-2 bg-blue-500/20 shadow-[0_0_8px_rgba(59,130,246,0.3)]'
                : profile.is_active
                ? 'border-green-500/50'
                : 'hover:bg-muted/50'
            }`}
            onClick={() => selectProfile(profile)}
          >
            <div className='flex items-center justify-between'>
              <div className='flex items-center gap-2'>
                <span
                  className={`font-medium ${
                    profile.name.toUpperCase() !== 'DEFAULT' ? 'text-yellow-400' : ''
                  }`}
                >
                  {profile.name}
                </span>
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
                  <h2
                    className={`text-2xl font-bold ${
                      selectedProfile.name.toUpperCase() !== 'DEFAULT' ? 'text-yellow-400' : ''
                    }`}
                  >
                    {selectedProfile.name}
                  </h2>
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
                  <span className='text-muted-foreground self-center'>up to</span>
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
                    className='w-16 px-1 py-1 border rounded-md bg-background text-sm text-center'
                    min={1}
                    max={100}
                  />
                  <div className='flex items-center gap-2'>
                    <Label path='management.daily_loss_limit'>Daily Loss Limit ($):</Label>
                    <input
                      type='number'
                      value={editedSettings.management.daily_loss_limit ?? ''}
                      onChange={(e) => {
                        const val = e.target.value
                        updateManagement({
                          daily_loss_limit: val === '' ? null : parseFloat(val) || null,
                        })
                      }}
                      className='w-28 px-1 py-1 border rounded-md bg-background text-sm text-center'
                      min={0}
                      step={50}
                      placeholder='Off'
                    />
                  </div>
                  <div
                    className='flex items-center gap-2'
                    title='Block new auto-trades after this time during RTH (PT). Does not apply during extended hours. Leave empty to disable.'
                  >
                    <Label path='management.last_entry_time_during_rth'>Last Entry (RTH):</Label>
                    <input
                      type='time'
                      value={editedSettings.management.last_entry_time_during_rth ?? ''}
                      onChange={(e) => {
                        const val = e.target.value
                        updateManagement({
                          last_entry_time_during_rth: val === '' ? null : val,
                        })
                      }}
                      className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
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
                    <Label
                      htmlFor='allow_opening_trades_during_extended_hours'
                      path='management.allow_opening_trades_during_extended_hours'
                    >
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
                    <Label
                      htmlFor='close_trades_at_end_of_rth'
                      path='management.close_trades_at_end_of_rth'
                    >
                      Close trades at end of RTH
                    </Label>
                  </div>
                </div>
              </Section>

              {/* Contracts */}
              <Section title='Contracts'>
                <div className='flex items-end gap-6'>
                  <div className='flex items-center gap-2'>
                    <Label path='management.max_open_contracts_rth'>Max open (RTH):</Label>
                    <input
                      type='number'
                      value={editedSettings.management.max_open_contracts_rth || 3}
                      onChange={(e) =>
                        updateManagement({
                          max_open_contracts_rth: parseInt(e.target.value) || 3,
                        })}
                      className='w-16 px-1 py-1 border rounded-md bg-background text-sm text-center'
                      min={1}
                      max={20}
                    />
                  </div>
                  <div
                    className='flex items-center gap-2'
                    title='Maximum contracts allowed overnight. At EOD, excess trades are closed (most profitable kept). Leave empty for no limit.'
                  >
                    <Label path='management.max_open_contracts_overnight'>
                      Max open (overnight):
                    </Label>
                    <input
                      type='number'
                      value={editedSettings.management.max_open_contracts_overnight ?? ''}
                      onChange={(e) => {
                        const val = e.target.value
                        updateManagement({
                          max_open_contracts_overnight: val === '' ? null : parseInt(val) || null,
                        })
                      }}
                      className='w-16 px-1 py-1 border rounded-md bg-background text-sm text-center'
                      min={1}
                      max={20}
                      placeholder='Off'
                    />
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
                <div className='space-y-3'>
                  {/* Level Congestion */}
                  <div className='space-y-2'>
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
                      <Label
                        path='qualification.gates.level_congestion'
                        className='text-sm font-medium text-muted-foreground'
                      >
                        Level Congestion
                      </Label>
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
                              Blocks trades when significant structural levels (daily MAs, prior RTH
                              high/low, settlement, FVG zones) are clustered nearby in the opposing
                              direction. Uses a 4-tier system: Tier 1/2 levels block individually
                              within congestion distance; Tier 3/4 levels block only when 2+ cluster
                              within cluster distance. Disabled by default.
                            </p>
                          </TooltipContent>
                        </Tooltip>
                      </TooltipProvider>
                    </div>
                    {editedSettings.qualification?.gates?.level_congestion?.enabled && (
                      <>
                        <div className='flex items-center gap-1.5 text-sm pl-7'>
                          <Label
                            path='qualification.gates.level_congestion.congestion_distance'
                            className='text-sm text-muted-foreground'
                          >
                            Congestion dist:
                          </Label>
                          <input
                            type='number'
                            value={editedSettings.qualification?.gates?.level_congestion
                              ?.congestion_distance ?? ''}
                            placeholder={editedSettings.position?.ticker === 'MNQ' ? '25' : '10'}
                            onChange={(e) => {
                              const val = e.target.value ? parseFloat(e.target.value) : undefined
                              updateQualification({
                                gates: {
                                  ...editedSettings.qualification?.gates,
                                  level_congestion: {
                                    ...editedSettings.qualification?.gates?.level_congestion,
                                    enabled: true,
                                    congestion_distance: val,
                                  },
                                },
                              })
                            }}
                            className='w-16 px-2 py-1 border rounded bg-background text-sm'
                            min='0.1'
                            step='0.5'
                          />
                        </div>
                        <div className='flex items-center gap-1.5 text-sm pl-7'>
                          <Label
                            path='qualification.gates.level_congestion.cluster_distance'
                            className='text-sm text-muted-foreground'
                          >
                            Cluster dist:
                          </Label>
                          <input
                            type='number'
                            value={editedSettings.qualification?.gates?.level_congestion
                              ?.cluster_distance ?? ''}
                            placeholder={editedSettings.position?.ticker === 'MNQ' ? '12.5' : '5'}
                            onChange={(e) => {
                              const val = e.target.value ? parseFloat(e.target.value) : undefined
                              updateQualification({
                                gates: {
                                  ...editedSettings.qualification?.gates,
                                  level_congestion: {
                                    ...editedSettings.qualification?.gates?.level_congestion,
                                    enabled: true,
                                    cluster_distance: val,
                                  },
                                },
                              })
                            }}
                            className='w-16 px-2 py-1 border rounded bg-background text-sm'
                            min='0.1'
                            step='0.5'
                          />
                        </div>
                        <div className='flex items-center gap-3 text-sm pl-7'>
                          <input
                            type='checkbox'
                            checked={editedSettings.qualification?.gates?.level_congestion
                              ?.cross_ticker?.enabled ?? false}
                            onChange={(e) => {
                              const siblingTicker = editedSettings.position?.ticker === 'MNQ'
                                ? 'MES'
                                : 'MNQ'
                              updateQualification({
                                gates: {
                                  ...editedSettings.qualification?.gates,
                                  level_congestion: {
                                    ...editedSettings.qualification?.gates?.level_congestion,
                                    enabled: editedSettings.qualification?.gates?.level_congestion
                                      ?.enabled ?? false,
                                    cross_ticker: {
                                      enabled: e.target.checked,
                                      ticker: siblingTicker,
                                      weight: editedSettings.qualification?.gates?.level_congestion
                                        ?.cross_ticker?.weight ?? 0.5,
                                    },
                                  },
                                },
                              })
                            }}
                            className='h-4 w-4'
                          />
                          <Label
                            path='qualification.gates.level_congestion.cross_ticker'
                            className='text-sm text-muted-foreground'
                          >
                            Use cross-ticker levels
                          </Label>
                          <TooltipProvider>
                            <Tooltip>
                              <TooltipTrigger asChild>
                                <span className='cursor-help shrink-0 inline-flex'>
                                  <Info size={14} className='text-blue-400' />
                                </span>
                              </TooltipTrigger>
                              <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                                <p className='font-medium mb-1'>Cross-Ticker Levels</p>
                                <p>
                                  Include structural levels from the sibling instrument
                                  ({editedSettings.position?.ticker === 'MNQ' ? 'MES' : 'MNQ'}) in
                                  the congestion check. Sibling levels are converted to the traded
                                  ticker's price space using the real-time price ratio.
                                </p>
                                <p className='mt-1'>
                                  <strong>Weight</strong>{' '}
                                  controls how much cross-ticker levels count. At 0.50, a
                                  cross-ticker level must be twice as close as a native level to
                                  block. At 1.00, they are treated identically. Lower = more muting.
                                </p>
                              </TooltipContent>
                            </Tooltip>
                          </TooltipProvider>
                          {editedSettings.qualification?.gates?.level_congestion?.cross_ticker
                            ?.enabled && (
                            <label className='flex items-center gap-1.5'>
                              <Label
                                path='qualification.gates.level_congestion.cross_ticker.weight'
                                className='text-sm text-muted-foreground'
                              >
                                Weight:
                              </Label>
                              <input
                                type='number'
                                value={editedSettings.qualification?.gates?.level_congestion
                                  ?.cross_ticker?.weight ?? 0.5}
                                onChange={(e) => {
                                  const val = e.target.value ? parseFloat(e.target.value) : 0.5
                                  updateQualification({
                                    gates: {
                                      ...editedSettings.qualification?.gates,
                                      level_congestion: {
                                        ...editedSettings.qualification?.gates?.level_congestion,
                                        enabled:
                                          editedSettings.qualification?.gates?.level_congestion
                                            ?.enabled ?? false,
                                        cross_ticker: {
                                          enabled:
                                            editedSettings.qualification?.gates?.level_congestion
                                              ?.cross_ticker?.enabled ?? false,
                                          ticker:
                                            editedSettings.qualification?.gates?.level_congestion
                                              ?.cross_ticker?.ticker ?? '',
                                          weight: val,
                                        },
                                      },
                                    },
                                  })
                                }}
                                className='w-16 px-2 py-1 border rounded bg-background text-sm'
                                min='0.05'
                                max='1'
                                step='0.05'
                              />
                            </label>
                          )}
                        </div>
                      </>
                    )}
                  </div>

                  {/* Opposing Conviction */}
                  <div className='flex items-center gap-3 min-h-[32px]'>
                    <input
                      type='checkbox'
                      checked={editedSettings.qualification?.gates?.opposing_conviction?.enabled
                        ?? false}
                      onChange={(e) =>
                        updateQualification({
                          gates: {
                            ...editedSettings.qualification?.gates,
                            opposing_conviction: {
                              enabled: e.target.checked,
                            },
                          },
                        })}
                      className='h-4 w-4'
                    />
                    <Label
                      path='qualification.gates.opposing_conviction'
                      className='text-sm font-medium text-muted-foreground'
                    >
                      Opposing Conviction
                    </Label>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='cursor-help shrink-0 inline-flex'>
                            <Info size={14} className='text-blue-400' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
                          <p className='font-medium mb-1'>Opposing Conviction Gate</p>
                          <p>
                            Blocks REV/REVM trades when the opposing side's candle bodies are too
                            strong relative to the trade direction. Compares the ratio of opposing
                            vs. trade-direction body sizes using 5-min candle SMAs. A ratio below
                            the threshold means the trade direction is dominating and the trade is
                            allowed. Threshold is set automatically per ticker based on backtesting:
                            0.5 for MNQ, 0.7 for MES.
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
                  {/* Alert type checkboxes with inline window editors */}
                  <div className='space-y-[21px]'>
                    {/* REV - Reversals */}
                    {(() => {
                      const windows = getWindows('rev')
                      return (
                        <div className='space-y-2'>
                          <div className='flex items-center gap-3 text-sm'>
                            <input
                              type='checkbox'
                              checked={getAlertTypeEnabled('rev')}
                              onChange={(e) => updateAlertType('rev', e.target.checked)}
                              className='h-4 w-4'
                            />
                            <Label path='qualification.alert_types.rev' className='text-sm'>
                              Reversals (REV)
                            </Label>
                            {windows.length < 6 && (
                              <button
                                type='button'
                                onClick={() => addWindow('rev')}
                                className='text-xs text-blue-400 hover:text-blue-300 flex items-center gap-0.5'
                              >
                                <Plus size={12} />
                                Window
                              </button>
                            )}
                          </div>
                          {windows.map((w, i) => (
                            <div key={i} className='flex items-center gap-1.5 text-sm pl-7'>
                              <input
                                type='checkbox'
                                checked={w.enabled ?? true}
                                onChange={(e) =>
                                  updateWindow('rev', i, { enabled: e.target.checked })}
                                className='h-4 w-4'
                                title='Enable/disable this window'
                              />
                              <input
                                type='time'
                                value={w.start}
                                onChange={(e) =>
                                  updateWindow('rev', i, { start: e.target.value })}
                                className='px-2 py-1 border rounded bg-background text-sm w-[90px]'
                              />
                              <span className='text-muted-foreground'>to</span>
                              <input
                                type='time'
                                value={w.end}
                                onChange={(e) =>
                                  updateWindow('rev', i, { end: e.target.value })}
                                className='px-2 py-1 border rounded bg-background text-sm w-[90px]'
                              />
                              <span className='text-muted-foreground'>PT</span>
                              <input
                                type='text'
                                value={w.label ?? ''}
                                onChange={(e) =>
                                  updateWindow('rev', i, { label: e.target.value || undefined })}
                                placeholder='Label'
                                className='px-2 py-1 border rounded bg-background text-sm flex-1'
                              />
                              <button
                                type='button'
                                onClick={() => removeWindow('rev', i)}
                                className='text-red-500 hover:text-red-400'
                              >
                                <X size={14} />
                              </button>
                            </div>
                          ))}
                        </div>
                      )
                    })()}

                    {/* FVGREV - FVG Zone Reversals */}
                    <div className='space-y-2'>
                      <div className='flex items-center gap-3 text-sm'>
                        <input
                          type='checkbox'
                          checked={getAlertTypeEnabled('fvgrev')}
                          onChange={(e) => updateFvgrevConfig({ enabled: e.target.checked })}
                          className='h-4 w-4'
                        />
                        <Label path='qualification.alert_types.fvgrev' className='text-sm'>
                          FVG Reversal (FVGREV)
                        </Label>
                        <TooltipProvider delayDuration={200}>
                          <Tooltip>
                            <TooltipTrigger>
                              <Info size={14} className='text-muted-foreground' />
                            </TooltipTrigger>
                            <TooltipContent
                              side='right'
                              className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                            >
                              <p className='font-semibold mb-1'>FVGREV Baked-in Exit Rules</p>
                              <p>
                                Stale Trade BE (ON only): If a trade hasn't reached +35 pts within
                                60 minutes during the overnight session, the stop moves to
                                breakeven. ON trades that stall below +35 pts are likely losers.
                              </p>
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      </div>
                      {getAlertTypeEnabled('fvgrev') && (
                        <div className='flex flex-col gap-2 pl-7'>
                          <div className='flex items-center gap-2 text-sm'>
                            <input
                              type='checkbox'
                              checked={getFvgrevConfig()?.rev_dc_exit_enabled ?? true}
                              onChange={(e) =>
                                updateFvgrevConfig({ rev_dc_exit_enabled: e.target.checked })}
                              className='h-4 w-4'
                            />
                            <Label path='qualification.alert_types.fvgrev.rev_dc_exit_enabled'>
                              REV trade alert may also close FVGREV trades
                            </Label>
                          </div>
                        </div>
                      )}
                    </div>

                    {/* BBREV - BB %B Crossover */}
                    <div className='space-y-2'>
                      <div className='flex items-center gap-3 text-sm'>
                        <input
                          type='checkbox'
                          checked={getAlertTypeEnabled('bbrev')}
                          onChange={(e) => updateBbrevConfig({ enabled: e.target.checked })}
                          className='h-4 w-4'
                        />
                        <Label path='qualification.alert_types.bbrev' className='text-sm'>
                          BB %B Crossover (BBREV_CROSS)
                        </Label>
                        <TooltipProvider delayDuration={200}>
                          <Tooltip>
                            <TooltipTrigger>
                              <Info size={14} className='text-muted-foreground' />
                            </TooltipTrigger>
                            <TooltipContent
                              side='right'
                              className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                            >
                              <p className='font-semibold mb-1'>BBREV Baked-in Exit Rules</p>
                              <p className='mb-1'>
                                Stale Trade BE (RTH only): If a trade hasn't reached +30 pts within
                                5 minutes during RTH, the stop moves to breakeven. RTH BBREV trades
                                that stall early are unlikely to develop into runners.
                              </p>
                              <p className='mb-1'>
                                Blocked hours for opening new trades: 4 AM, 3 PM, 5 PM, and 10 PM PT
                                are excluded — these hours have 14–22% win rates with high stop-loss
                                concentration. A blocked alert will still close an open BBREV trade
                                in the opposing direction.
                              </p>
                              <p className='mb-1'>
                                Alerts where BB %B has already crossed the midline (0.5) are
                                automatically skipped — the reversal has played out.
                              </p>
                              <p>
                                Exits: Trades close via opposing BBREV direction change. The
                                profile-level Stop Loss and Take Profit settings do not apply.
                              </p>
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      </div>
                      {getAlertTypeEnabled('bbrev') && (
                        <div className='flex flex-col gap-2 pl-7'>
                          <div className='flex items-center gap-2 text-sm'>
                            <Label path='qualification.alert_types.bbrev.stop_initial'>
                              Stop:
                            </Label>
                            <input
                              type='number'
                              value={getBbrevConfig()?.stop_initial ?? 30}
                              onChange={(e) =>
                                updateBbrevConfig({
                                  stop_initial: parseFloat(e.target.value) || 30,
                                })}
                              className='px-2 py-1 border rounded bg-background text-sm w-[70px]'
                              min={5}
                              step={5}
                            />
                            <span className='text-muted-foreground'>pts</span>
                            <Label path='qualification.alert_types.bbrev.tighter_trigger'>
                              BE at:
                            </Label>
                            <input
                              type='number'
                              value={getBbrevConfig()?.tighter_trigger ?? 50}
                              onChange={(e) => {
                                const val = parseFloat(e.target.value)
                                updateBbrevConfig({ tighter_trigger: val || null })
                              }}
                              className='px-2 py-1 border rounded bg-background text-sm w-[70px]'
                              min={5}
                              step={5}
                              placeholder='Off'
                            />
                            <span className='text-muted-foreground'>pts</span>
                          </div>
                          <div className='flex items-center gap-2 text-sm'>
                            <input
                              type='checkbox'
                              checked={getBbrevConfig()?.sma_exit_enabled ?? false}
                              onChange={(e) =>
                                updateBbrevConfig({ sma_exit_enabled: e.target.checked })}
                              className='h-4 w-4'
                            />
                            <Label path='qualification.alert_types.bbrev.sma_exit_enabled'>
                              1m 200 SMA exit
                            </Label>
                          </div>
                        </div>
                      )}
                    </div>

                    {/* MAC - Overnight EMA Crosses */}
                    <div className='space-y-2'>
                      <div className='flex items-center gap-3 text-sm'>
                        <input
                          type='checkbox'
                          checked={getAlertTypeEnabled('mac')}
                          onChange={(e) => {
                            const existing = editedSettings.qualification.alert_types?.mac
                            const base = typeof existing === 'object' && existing !== null
                              ? existing
                              : MAC_DEFAULT_CONFIG
                            updateQualification({
                              alert_types: {
                                ...editedSettings.qualification.alert_types,
                                mac: { ...base, enabled: e.target.checked },
                              },
                            })
                          }}
                          className='h-4 w-4'
                        />
                        <Label path='qualification.alert_types.mac' className='text-sm'>
                          Overnight EMA Crosses (MAC)
                        </Label>
                        <TooltipProvider delayDuration={200}>
                          <Tooltip>
                            <TooltipTrigger>
                              <Info size={14} className='text-muted-foreground' />
                            </TooltipTrigger>
                            <TooltipContent
                              side='right'
                              className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                            >
                              <p className='font-semibold mb-1'>Overnight EMA Crosses (MAC)</p>
                              <p className='mb-1'>
                                Trades 5m 8/21 EMA golden and death crosses during the overnight
                                session (15:00–06:30 PT). MAC defers to FVGREV — it will not open
                                while an FVGREV trade is active.
                              </p>
                              <p className='mb-1'>
                                Same-direction re-entry is allowed only when the previous MAC trade
                                hit all take profit targets, indicating strong trend continuation.
                              </p>
                              <p>
                                Exits: Trades close when price loses the 1m 200 SMA by the
                                threshold, or hits the fixed stop. The profile-level Stop Loss and
                                Take Profit settings do not apply to this strategy.
                              </p>
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      </div>
                      {getAlertTypeEnabled('mac') && (
                        <div className='flex flex-col gap-2 pl-7'>
                          <div className='flex items-center gap-2 text-sm'>
                            <Label path='qualification.alert_types.mac.exit_settings.stop_loss.initial'>
                              Stop Loss:
                            </Label>
                            <input
                              type='number'
                              value={getMacExitSettings()?.stop_loss?.initial ?? 20}
                              onChange={(e) =>
                                updateMacExitSettings({
                                  stop_loss: { initial: parseFloat(e.target.value) || 20 },
                                })}
                              className='px-2 py-1 border rounded bg-background text-sm w-[70px]'
                              min={1}
                              step={1}
                            />
                            <span className='text-muted-foreground'>pts</span>
                          </div>
                          <div className='flex items-center gap-2 text-sm'>
                            <Label path='qualification.alert_types.mac.exit_settings.sma_exit.threshold_points'>
                              SMA Loss Threshold:
                            </Label>
                            <input
                              type='number'
                              value={getMacExitSettings()?.sma_exit?.threshold_points ?? 5}
                              onChange={(e) =>
                                updateMacExitSettings({
                                  sma_exit: {
                                    enabled: true,
                                    period: 200,
                                    threshold_points: parseFloat(e.target.value) || 5,
                                  },
                                })}
                              className='px-2 py-1 border rounded bg-background text-sm w-[70px]'
                              min={0}
                              step={0.5}
                            />
                            <span className='text-muted-foreground'>pts</span>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </Section>

              {/* Exit Settings */}
              <Section title='Exit Settings'>
                <div className='space-y-2'>
                  {/* Stop Loss - points against trade (always positive) */}
                  <div>
                    <div className='flex items-center gap-3 min-h-[32px]'>
                      <input
                        type='checkbox'
                        checked={editedSettings.management.exit_settings?.stop_loss?.initial
                          != null}
                        onChange={(e) =>
                          updateManagement({
                            exit_settings: {
                              ...editedSettings.management.exit_settings,
                              stop_loss: e.target.checked
                                ? {
                                  ...editedSettings.management.exit_settings?.stop_loss,
                                  initial:
                                    editedSettings.management.exit_settings?.stop_loss?.initial
                                      ?? 10,
                                }
                                : editedSettings.management.exit_settings?.stop_loss?.tighter
                                ? {
                                  tighter:
                                    editedSettings.management.exit_settings.stop_loss.tighter,
                                }
                                : undefined,
                            },
                          })}
                        className='h-4 w-4'
                      />
                      <Label
                        path='management.exit_settings.stop_loss.initial'
                        className='text-sm font-medium text-muted-foreground'
                      >
                        Stop Loss:
                      </Label>

                      {editedSettings.management.exit_settings?.stop_loss?.initial != null && (
                        <>
                          <input
                            type='number'
                            value={editedSettings.management.exit_settings?.stop_loss?.initial
                              ?? 10}
                            onChange={(e) =>
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  stop_loss: {
                                    ...editedSettings.management.exit_settings?.stop_loss,
                                    initial: parseFloat(e.target.value) || 10,
                                  },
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

                    {/* Tighter Stop (under Stop Loss) */}
                    {editedSettings.management.exit_settings?.stop_loss && (
                      <div className='ml-7 mt-2'>
                        <div className='flex items-center gap-2'>
                          <input
                            type='checkbox'
                            checked={editedSettings.management.exit_settings.stop_loss
                              .tighter?.enabled ?? false}
                            onChange={(e) => {
                              const sl = editedSettings.management.exit_settings!.stop_loss!
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  stop_loss: {
                                    ...sl,
                                    tighter: {
                                      enabled: e.target.checked,
                                      stop_points: sl.tighter?.stop_points ?? 5,
                                      trigger_points: sl.tighter?.trigger_points ?? 15,
                                    },
                                  },
                                },
                              })
                            }}
                            className='h-4 w-4'
                          />
                          {editedSettings.management.exit_settings.stop_loss.tighter?.enabled
                            ? (
                              <>
                                <Label path='management.exit_settings.stop_loss.tighter'>
                                  Move stop to
                                </Label>
                                <input
                                  type='number'
                                  min='0'
                                  step='1'
                                  value={editedSettings.management.exit_settings.stop_loss
                                    .tighter?.stop_points ?? 5}
                                  onChange={(e) => {
                                    const val = Math.max(0, parseFloat(e.target.value) || 5)
                                    const sl = editedSettings.management.exit_settings!.stop_loss!
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        stop_loss: {
                                          ...sl,
                                          tighter: {
                                            ...sl.tighter!,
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
                                  value={editedSettings.management.exit_settings.stop_loss
                                    .tighter?.trigger_points ?? 15}
                                  onChange={(e) => {
                                    const val = Math.max(1, parseFloat(e.target.value) || 15)
                                    const sl = editedSettings.management.exit_settings!.stop_loss!
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        stop_loss: {
                                          ...sl,
                                          tighter: {
                                            ...sl.tighter!,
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
                              <Label
                                path='management.exit_settings.stop_loss.tighter'
                                className='text-sm text-muted-foreground/50'
                              >
                                Tighten stop loss after reaching profit threshold
                              </Label>
                            )}
                        </div>
                      </div>
                    )}

                    {/* Stop on TP — move stop when first TP target fires */}
                    {editedSettings.management.exit_settings?.stop_loss && (
                      <div className='ml-7 mt-2'>
                        <div className='flex items-center gap-2'>
                          <input
                            type='checkbox'
                            checked={editedSettings.management.exit_settings.stop_loss
                              .stop_on_tp_points != null}
                            onChange={(e) => {
                              const sl = editedSettings.management.exit_settings!.stop_loss!
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  stop_loss: {
                                    ...sl,
                                    stop_on_tp_points: e.target.checked
                                      ? (sl.stop_on_tp_points ?? 0)
                                      : undefined,
                                  },
                                },
                              })
                            }}
                            className='h-4 w-4'
                          />
                          {editedSettings.management.exit_settings.stop_loss.stop_on_tp_points
                              != null
                            ? (
                              <>
                                <Label path='management.exit_settings.stop_loss.stop_on_tp_points'>
                                  Move stop to
                                </Label>
                                <input
                                  type='number'
                                  min='0'
                                  step='1'
                                  value={editedSettings.management.exit_settings.stop_loss
                                    .stop_on_tp_points ?? 0}
                                  onChange={(e) => {
                                    const val = Math.max(0, parseFloat(e.target.value) || 0)
                                    const sl = editedSettings.management.exit_settings!.stop_loss!
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        stop_loss: {
                                          ...sl,
                                          stop_on_tp_points: val,
                                        },
                                      },
                                    })
                                  }}
                                  className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                                />
                                <span className='text-sm text-muted-foreground'>pts at TP1</span>
                              </>
                            )
                            : (
                              <Label
                                path='management.exit_settings.stop_loss.stop_on_tp_points'
                                className='text-sm text-muted-foreground/50'
                              >
                                Move stop when first take profit target is hit
                              </Label>
                            )}
                        </div>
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
                                    ?.key_level
                                    ?? {
                                      enabled: true,
                                      max_targets: 1,
                                      distribution: [100],
                                      min_target_spacing: 15,
                                    },
                                  remainder: editedSettings.management.exit_settings?.take_profit
                                    ?.remainder ?? { enabled: true, points: 40 },
                                  fallback_pts: editedSettings.management.exit_settings?.take_profit
                                    ?.fallback_pts ?? 100,
                                }
                                : undefined,
                            },
                          })}
                        className='h-4 w-4'
                      />
                      <Label
                        path='management.exit_settings.take_profit'
                        className='text-sm font-medium text-muted-foreground'
                      >
                        Take Profit:
                      </Label>
                    </div>

                    {editedSettings.management.exit_settings?.take_profit != null && (
                      <div className='ml-7 space-y-2'>
                        {/* Min level distance */}
                        <div className='flex items-center gap-2'>
                          <Label path='management.exit_settings.take_profit.min_level_distance_points'>
                            Consider levels at least
                          </Label>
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

                        {/* Key Level settings (always shown when TP enabled) */}
                        {editedSettings.management.exit_settings.take_profit.key_level?.enabled && (
                          <div className='space-y-2'>
                            <div className='flex items-center gap-2'>
                              <Label path='management.exit_settings.take_profit.key_level.max_targets'>
                                <span className='text-sm text-muted-foreground'>Targets:</span>
                              </Label>
                              <input
                                type='number'
                                min='1'
                                max='2'
                                value={editedSettings.management.exit_settings.take_profit
                                  .key_level?.max_targets ?? 1}
                                onChange={(e) => {
                                  const n = Math.max(1, Math.min(2, parseInt(e.target.value) || 1))
                                  const tp = editedSettings.management.exit_settings!.take_profit!
                                  const oldDist = tp.key_level?.distribution ?? [100]
                                  // Build new distribution: keep existing entries, pad or trim
                                  let newDist: number[]
                                  if (n === 1) {
                                    newDist = [100]
                                  } else {
                                    newDist = [70, 30]
                                  }
                                  // Preserve existing distribution if length matches
                                  if (oldDist.length === n) newDist = oldDist
                                  updateManagement({
                                    exit_settings: {
                                      ...editedSettings.management.exit_settings,
                                      take_profit: {
                                        ...tp,
                                        key_level: {
                                          ...tp.key_level!,
                                          max_targets: n,
                                          distribution: newDist,
                                        },
                                      },
                                    },
                                  })
                                }}
                                className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                              />
                              {(editedSettings.management.exit_settings.take_profit
                                  .key_level?.max_targets ?? 1) >= 2
                                ? (
                                  <>
                                    <span className='text-sm text-muted-foreground'>
                                      Distribution:
                                    </span>
                                    <button
                                      type='button'
                                      onClick={() => {
                                        const tp = editedSettings.management.exit_settings!
                                          .take_profit!
                                        const dist = tp.key_level?.distribution ?? [30, 70]
                                        const newFirst = Math.max(5, dist[0] - 5)
                                        updateManagement({
                                          exit_settings: {
                                            ...editedSettings.management.exit_settings,
                                            take_profit: {
                                              ...tp,
                                              key_level: {
                                                ...tp.key_level!,
                                                distribution: [newFirst, 100 - newFirst],
                                              },
                                            },
                                          },
                                        })
                                      }}
                                      disabled={(editedSettings.management.exit_settings.take_profit
                                        .key_level?.distribution?.[0] ?? 30) <= 5}
                                      className='px-1.5 py-0.5 border rounded bg-background text-sm disabled:opacity-30'
                                    >
                                      −
                                    </button>
                                    <span className='text-sm font-mono min-w-[4rem] text-center'>
                                      {(editedSettings.management.exit_settings.take_profit
                                        .key_level?.distribution ?? [30, 70]).join('/')}%
                                    </span>
                                    <button
                                      type='button'
                                      onClick={() => {
                                        const tp = editedSettings.management.exit_settings!
                                          .take_profit!
                                        const dist = tp.key_level?.distribution ?? [30, 70]
                                        const newFirst = Math.min(95, dist[0] + 5)
                                        updateManagement({
                                          exit_settings: {
                                            ...editedSettings.management.exit_settings,
                                            take_profit: {
                                              ...tp,
                                              key_level: {
                                                ...tp.key_level!,
                                                distribution: [newFirst, 100 - newFirst],
                                              },
                                            },
                                          },
                                        })
                                      }}
                                      disabled={(editedSettings.management.exit_settings.take_profit
                                        .key_level?.distribution?.[0] ?? 30) >= 95}
                                      className='px-1.5 py-0.5 border rounded bg-background text-sm disabled:opacity-30'
                                    >
                                      +
                                    </button>
                                  </>
                                )
                                : (
                                  <span className='text-sm text-muted-foreground'>
                                    Distribution: 100%
                                  </span>
                                )}
                            </div>
                            <div className='flex items-center gap-2'>
                              <Label path='management.exit_settings.take_profit.key_level.min_target_spacing'>
                                <span className='text-sm text-muted-foreground'>Min spacing:</span>
                              </Label>
                              <input
                                type='number'
                                min='5'
                                step='5'
                                value={editedSettings.management.exit_settings.take_profit
                                  .key_level?.min_target_spacing ?? 15}
                                onChange={(e) => {
                                  const v = Math.max(5, parseFloat(e.target.value) || 15)
                                  const tp = editedSettings.management.exit_settings!.take_profit!
                                  updateManagement({
                                    exit_settings: {
                                      ...editedSettings.management.exit_settings,
                                      take_profit: {
                                        ...tp,
                                        key_level: {
                                          ...tp.key_level!,
                                          min_target_spacing: v,
                                        },
                                      },
                                    },
                                  })
                                }}
                                className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                              />
                              <span className='text-sm text-muted-foreground'>
                                pts between targets
                              </span>
                            </div>
                          </div>
                        )}

                        {/* Remainder TP hidden — dead config with 2 TPs at 100% distribution */}

                        {/* Fallback TP */}
                        <div className='mt-2 flex items-center gap-2'>
                          <Label
                            path='management.exit_settings.take_profit.fallback_pts'
                            className='text-sm text-muted-foreground'
                          >
                            TP1 fallback if no key levels within:
                          </Label>
                          <input
                            type='number'
                            value={editedSettings.management.exit_settings?.take_profit
                              ?.fallback_pts ?? ''}
                            onChange={(e) => {
                              const tp = editedSettings.management.exit_settings!.take_profit!
                              const val = e.target.value ? parseFloat(e.target.value) : null
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  take_profit: {
                                    ...tp,
                                    fallback_pts: val,
                                  },
                                },
                              })
                            }}
                            placeholder='off'
                            className='w-20 px-2 py-1.5 border rounded bg-background text-sm'
                            step='5'
                            min='0'
                          />
                          <span className='text-sm text-muted-foreground'>
                            pts (TP2 auto-sets to 1.4x based on backtesting)
                          </span>
                        </div>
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
  { children, className, htmlFor, path }: {
    children: React.ReactNode
    className?: string
    htmlFor?: string
    path?: string
  },
) {
  const label = (
    <label htmlFor={htmlFor} className={className ?? 'text-sm text-muted-foreground'}>
      {children}
    </label>
  )
  if (!path) return label
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>{label}</TooltipTrigger>
        <TooltipContent
          side='top'
          className='bg-blue-600 text-white border-blue-600 font-mono text-xs'
        >
          <span className='inline-flex items-center gap-1.5'>
            {path}
            <Copy
              size={11}
              className='cursor-pointer opacity-70 hover:opacity-100 shrink-0'
              onClick={(e) => {
                e.stopPropagation()
                navigator.clipboard.writeText(path)
              }}
            />
          </span>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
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
