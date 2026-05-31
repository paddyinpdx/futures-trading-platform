import { api } from '@/api/client'
import type { TradingProfile, TradingProfileSettings } from '@/api/types'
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
import type {
  FVGREVAlertTypeConfig,
  HTFMRSettings,
  HTFMRSourceSettings,
  TimeWindow,
} from '@/types/profile'
import { Check, Copy, Info, Play, Plus, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'

const ALLOWED_TICKERS = ['MES', 'MNQ']

export function TradingProfiles() {
  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const [loading, setLoading] = useState(true)
  const [selectedProfile, setSelectedProfile] = useState<TradingProfile | null>(null)
  const [editedSettings, setEditedSettings] = useState<TradingProfileSettings | null>(null)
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
    setHasChanges(migrated) // Mark dirty if settings were migrated
  }

  const handleActivate = async (name: string) => {
    try {
      const profile = await api.activateTradingProfile(name)
      const ticker = profile.settings?.position?.ticker ?? null
      setActiveProfile(profile.name, ticker)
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
          exit_settings: editedSettings.management?.exit_settings,
        },
      }
      const updated = await api.updateTradingProfile(selectedProfile.name, {
        settings: settingsToSave,
        description: selectedProfile.description || undefined,
      })
      if (updated.is_active) {
        const ticker = updated.settings?.position?.ticker ?? null
        setActiveProfile(updated.name, ticker)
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

  // FVGREV helpers
  const getFvgrevConfig = (): FVGREVAlertTypeConfig => {
    const cfg = editedSettings.qualification.alert_types?.fvgrev
    return typeof cfg === 'object' && cfg !== null ? cfg : { enabled: false }
  }

  const updateFvgrevConfig = (updates: Record<string, unknown>) => {
    updateQualification({
      alert_types: {
        ...editedSettings.qualification.alert_types,
        fvgrev: { ...getFvgrevConfig(), ...updates },
      },
    })
  }

  // HTFMR helpers
  const DEFAULT_HTFMR: HTFMRSettings = {
    enabled: false,
    sources: {
      lrctag: {
        enabled: true,
        sides: ['upper'],
        require_slope_with_trend: true,
        tp_multiplier: 1.2,
        sl_pad_pts: 60,
      },
      htfpvtswp: {
        enabled: true,
        sides: ['upper', 'lower'],
        require_slope_with_trend: false,
        tp_multiplier: 1.5,
        sl_pad_pts: 40,
      },
    },
    zone: { width_pts: 50, near_offset_pts: 5 },
    window_hr: 24,
    fvg_overlap_lookback_hr: 2,
    source_dedup_window_min: 180,
  }

  const getHtfmr = (): HTFMRSettings => editedSettings.htfmr ?? DEFAULT_HTFMR

  const updateHtfmr = (updates: Partial<HTFMRSettings>) => {
    if (!editedSettings) return
    setEditedSettings({
      ...editedSettings,
      htfmr: { ...getHtfmr(), ...updates },
    })
    setHasChanges(true)
  }

  const updateHtfmrSource = (
    which: 'lrctag' | 'htfpvtswp',
    updates: Partial<HTFMRSourceSettings>,
  ) => {
    const current = getHtfmr()
    updateHtfmr({
      sources: {
        ...current.sources,
        [which]: { ...current.sources[which], ...updates },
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
                </div>
                <div className='flex flex-col gap-y-2 mt-2'>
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
                  <div
                    className='flex flex-col gap-2'
                    title='PT window during which qualified trade alerts produce pending_approval trades that you must approve before they go to IBKR. Live-only — ignored in backtests.'
                  >
                    <div className='flex items-center gap-2'>
                      <input
                        type='checkbox'
                        id='approval_window_enabled'
                        checked={editedSettings.management.approval_window?.enabled ?? false}
                        onChange={(e) =>
                          updateManagement({
                            approval_window: e.target.checked
                              ? {
                                enabled: true,
                                start: editedSettings.management.approval_window?.start ?? '06:30',
                                end: editedSettings.management.approval_window?.end ?? '07:30',
                                label: editedSettings.management.approval_window?.label,
                              }
                              : editedSettings.management.approval_window
                              ? {
                                ...editedSettings.management.approval_window,
                                enabled: false,
                              }
                              : null,
                          })}
                        className='h-4 w-4'
                      />
                      <Label
                        htmlFor='approval_window_enabled'
                        path='management.approval_window.enabled'
                      >
                        Approval Required Window
                      </Label>
                    </div>
                    {editedSettings.management.approval_window?.enabled && (
                      <div className='ml-6 flex items-center gap-3 flex-wrap'>
                        <div className='flex items-center gap-1'>
                          <Label
                            path='management.approval_window.start'
                            className='text-xs'
                          >
                            From:
                          </Label>
                          <input
                            type='time'
                            value={editedSettings.management.approval_window?.start ?? '06:30'}
                            onChange={(e) =>
                              updateManagement({
                                approval_window: {
                                  enabled: true,
                                  start: e.target.value,
                                  end: editedSettings.management.approval_window?.end ?? '07:30',
                                  label: editedSettings.management.approval_window?.label,
                                },
                              })}
                            className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                          />
                        </div>
                        <div className='flex items-center gap-1'>
                          <Label
                            path='management.approval_window.end'
                            className='text-xs'
                          >
                            To:
                          </Label>
                          <input
                            type='time'
                            value={editedSettings.management.approval_window?.end ?? '07:30'}
                            onChange={(e) =>
                              updateManagement({
                                approval_window: {
                                  enabled: true,
                                  start: editedSettings.management.approval_window?.start
                                    ?? '06:30',
                                  end: e.target.value,
                                  label: editedSettings.management.approval_window?.label,
                                },
                              })}
                            className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                          />
                        </div>
                        <span className='text-xs text-muted-foreground'>(PT)</span>
                      </div>
                    )}
                  </div>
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
                  {editedSettings.management.allow_opening_trades_during_extended_hours && (
                    <div
                      className='ml-6 flex items-center gap-4'
                      title='Choose when ext-hours entries become active. After 1300 PT = current behavior (allow 13:00-14:15 + overnight). After 1500 PT = skip the 13:00-15:00 pre-ON window, allow only the ON session.'
                    >
                      <div className='flex items-center gap-2'>
                        <input
                          type='radio'
                          id='extended_hours_start_post_1300'
                          name='extended_hours_start'
                          checked={(editedSettings.management.extended_hours_start
                            ?? 'post_1300') === 'post_1300'}
                          onChange={() => updateManagement({ extended_hours_start: 'post_1300' })}
                          className='h-4 w-4'
                        />
                        <Label
                          htmlFor='extended_hours_start_post_1300'
                          path='management.extended_hours_start'
                        >
                          After 13:00 PT
                        </Label>
                      </div>
                      <div className='flex items-center gap-2'>
                        <input
                          type='radio'
                          id='extended_hours_start_post_1500'
                          name='extended_hours_start'
                          checked={editedSettings.management.extended_hours_start === 'post_1500'}
                          onChange={() => updateManagement({ extended_hours_start: 'post_1500' })}
                          className='h-4 w-4'
                        />
                        <Label
                          htmlFor='extended_hours_start_post_1500'
                          path='management.extended_hours_start'
                        >
                          After 15:00 PT (skip pre-ON)
                        </Label>
                      </div>
                    </div>
                  )}
                  <div
                    className='flex items-center gap-2'
                    title='From 13:00 PT, best-effort move stops to break-even on in-profit trades (5pt MES / 12.5pt MNQ buffer). At 14:15 PT force-close anything still open so the account is flat before the CME maintenance window. Disable to let trades carry through the ON session.'
                  >
                    <input
                      type='checkbox'
                      id='close_trades_before_on_session'
                      checked={editedSettings.management.close_trades_before_on_session ?? true}
                      onChange={(e) =>
                        updateManagement({ close_trades_before_on_session: e.target.checked })}
                      className='h-4 w-4'
                    />
                    <Label
                      htmlFor='close_trades_before_on_session'
                      path='management.close_trades_before_on_session'
                    >
                      Close trades before ON session (14:15 PT)
                    </Label>
                  </div>
                  <div
                    className='flex items-center gap-2'
                    title='Force-close any trades still open at 13:55 PT on Friday so nothing carries over the weekend. Runs independently of the pre-ON flat setting.'
                  >
                    <input
                      type='checkbox'
                      id='go_flat_friday'
                      checked={editedSettings.management.go_flat_friday ?? true}
                      onChange={(e) => updateManagement({ go_flat_friday: e.target.checked })}
                      className='h-4 w-4'
                    />
                    <Label
                      htmlFor='go_flat_friday'
                      path='management.go_flat_friday'
                    >
                      Go flat Friday (@ 1355 PST)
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

              {/* Entry Settings */}
              <Section title='Entry Settings'>
                <div className='space-y-4'>
                  {/* Alert type checkboxes with inline window editors */}
                  <div className='space-y-[21px]'>
                    {/* HTFMR — HTF Mean Reversion */}
                    <div className='space-y-2'>
                      <div className='flex items-center gap-3 text-sm'>
                        <input
                          type='checkbox'
                          checked={getHtfmr().enabled}
                          onChange={(e) => updateHtfmr({ enabled: e.target.checked })}
                          className='h-4 w-4'
                        />
                        <Label path='htfmr.enabled' className='text-sm'>
                          HTF Mean Reversion (HTFMR)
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
                              <p className='font-semibold mb-1'>HTFMR</p>
                              <p>
                                Synthetic-zone reversal trades fired off LRCTAG / HTFPVTSWP alerts.
                                Backtest peak: PF 1.47, $25,955 net over 18 months MNQ (Dec 2024–May
                                2026). Default OFF until paper-validated.
                              </p>
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      </div>
                      {getHtfmr().enabled && (
                        <div className='space-y-4 pl-7'>
                          {/* LRCTAG */}
                          <div className='border-l-2 border-muted pl-3 space-y-2'>
                            <div className='flex items-center gap-3 text-sm'>
                              <input
                                type='checkbox'
                                checked={getHtfmr().sources.lrctag.enabled}
                                onChange={(e) =>
                                  updateHtfmrSource('lrctag', { enabled: e.target.checked })}
                                className='h-4 w-4'
                              />
                              <Label
                                path='htfmr.sources.lrctag.enabled'
                                className='text-sm font-medium'
                              >
                                LRCTAG (linreg σ-band tag)
                              </Label>
                            </div>
                            {getHtfmr().sources.lrctag.enabled && (
                              <div className='flex flex-col gap-2 text-sm pl-7'>
                                <div className='flex items-center gap-2'>
                                  <Label path='htfmr.sources.lrctag.tp_multiplier'>
                                    TP Boost:
                                  </Label>
                                  <input
                                    type='number'
                                    step='1'
                                    value={Math.round(
                                      (getHtfmr().sources.lrctag.tp_multiplier - 1) * 100,
                                    )}
                                    onChange={(e) =>
                                      updateHtfmrSource('lrctag', {
                                        tp_multiplier: 1 + Number(e.target.value) / 100,
                                      })}
                                    className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                    min={-50}
                                    max={400}
                                  />
                                  <span className='text-sm text-muted-foreground'>
                                    % over main TP
                                  </span>
                                  <TooltipProvider delayDuration={200}>
                                    <Tooltip>
                                      <TooltipTrigger>
                                        <Info size={14} className='text-muted-foreground' />
                                      </TooltipTrigger>
                                      <TooltipContent
                                        side='right'
                                        className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                                      >
                                        Percent above the profile's main TP that HTFMR trades from
                                        this source are expected to run. Applied to both TP1 and TP2
                                        at HTFMR trigger time. Backtest peak with FVGREV main TP at
                                        +100pt was +120pt for LRCTAG, hence +20% default.
                                      </TooltipContent>
                                    </Tooltip>
                                  </TooltipProvider>
                                </div>
                                <div className='flex items-center gap-2'>
                                  <Label path='htfmr.sources.lrctag.sl_pad_pts'>SL buffer:</Label>
                                  <input
                                    type='number'
                                    value={getHtfmr().sources.lrctag.sl_pad_pts}
                                    onChange={(e) =>
                                      updateHtfmrSource('lrctag', {
                                        sl_pad_pts: Number(e.target.value),
                                      })}
                                    className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                    min={5}
                                    max={200}
                                  />
                                  <span className='text-sm text-muted-foreground'>
                                    pts past opposite reversal zone boundary
                                  </span>
                                </div>
                              </div>
                            )}
                          </div>

                          {/* HTFPVTSWP */}
                          <div className='border-l-2 border-muted pl-3 space-y-2'>
                            <div className='flex items-center gap-3 text-sm'>
                              <input
                                type='checkbox'
                                checked={getHtfmr().sources.htfpvtswp.enabled}
                                onChange={(e) =>
                                  updateHtfmrSource('htfpvtswp', { enabled: e.target.checked })}
                                className='h-4 w-4'
                              />
                              <Label
                                path='htfmr.sources.htfpvtswp.enabled'
                                className='text-sm font-medium'
                              >
                                HTFPVTSWP (HTF pivot sweep)
                              </Label>
                            </div>
                            {getHtfmr().sources.htfpvtswp.enabled && (
                              <div className='flex flex-col gap-2 text-sm pl-7'>
                                <div className='flex items-center gap-2'>
                                  <Label path='htfmr.sources.htfpvtswp.tp_multiplier'>
                                    TP Boost:
                                  </Label>
                                  <input
                                    type='number'
                                    step='1'
                                    value={Math.round(
                                      (getHtfmr().sources.htfpvtswp.tp_multiplier - 1) * 100,
                                    )}
                                    onChange={(e) =>
                                      updateHtfmrSource('htfpvtswp', {
                                        tp_multiplier: 1 + Number(e.target.value) / 100,
                                      })}
                                    className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                    min={-50}
                                    max={400}
                                  />
                                  <span className='text-sm text-muted-foreground'>
                                    % over main TP
                                  </span>
                                  <TooltipProvider delayDuration={200}>
                                    <Tooltip>
                                      <TooltipTrigger>
                                        <Info size={14} className='text-muted-foreground' />
                                      </TooltipTrigger>
                                      <TooltipContent
                                        side='right'
                                        className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                                      >
                                        Percent above the profile's main TP that HTFMR trades from
                                        this source are expected to run. Applied to both TP1 and TP2
                                        at HTFMR trigger time. Backtest peak with FVGREV main TP at
                                        +100pt was +150pt for HTFPVTSWP, hence +50% default.
                                      </TooltipContent>
                                    </Tooltip>
                                  </TooltipProvider>
                                </div>
                                <div className='flex items-center gap-2'>
                                  <Label path='htfmr.sources.htfpvtswp.sl_pad_pts'>
                                    SL buffer:
                                  </Label>
                                  <input
                                    type='number'
                                    value={getHtfmr().sources.htfpvtswp.sl_pad_pts}
                                    onChange={(e) =>
                                      updateHtfmrSource('htfpvtswp', {
                                        sl_pad_pts: Number(e.target.value),
                                      })}
                                    className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                    min={5}
                                    max={200}
                                  />
                                  <span className='text-sm text-muted-foreground'>
                                    pts past opposite reversal zone boundary
                                  </span>
                                </div>
                              </div>
                            )}
                          </div>

                          {/* Shared (zone + lifecycle + gating) */}
                          <div className='border-l-2 border-muted pl-3 space-y-2'>
                            <div className='text-sm font-medium'>Shared</div>
                            <div className='flex flex-col gap-2 text-sm pl-3'>
                              <div className='flex items-center gap-2'>
                                <Label path='htfmr.zone.width_pts'>Zone width:</Label>
                                <input
                                  type='number'
                                  value={getHtfmr().zone.width_pts}
                                  onChange={(e) =>
                                    updateHtfmr({
                                      zone: {
                                        ...getHtfmr().zone,
                                        width_pts: Number(e.target.value),
                                      },
                                    })}
                                  className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                  min={10}
                                  max={200}
                                />
                                <span className='text-sm text-muted-foreground'>pts</span>
                                <TooltipProvider delayDuration={200}>
                                  <Tooltip>
                                    <TooltipTrigger>
                                      <Info size={14} className='text-muted-foreground' />
                                    </TooltipTrigger>
                                    <TooltipContent
                                      side='right'
                                      className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                                    >
                                      Total width of the synthetic reversal zone wrapped around the
                                      alert price. Backtest peak: 50 pts on MNQ. Wider zones catch
                                      more setups but at worse entries; narrower zones miss lots of
                                      triggers.
                                    </TooltipContent>
                                  </Tooltip>
                                </TooltipProvider>
                              </div>
                              <div className='flex items-center gap-2'>
                                <Label path='htfmr.zone.near_offset_pts'>Near offset:</Label>
                                <input
                                  type='number'
                                  value={getHtfmr().zone.near_offset_pts}
                                  onChange={(e) =>
                                    updateHtfmr({
                                      zone: {
                                        ...getHtfmr().zone,
                                        near_offset_pts: Number(e.target.value),
                                      },
                                    })}
                                  className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                  min={0}
                                  max={50}
                                />
                                <span className='text-sm text-muted-foreground'>pts</span>
                                <TooltipProvider delayDuration={200}>
                                  <Tooltip>
                                    <TooltipTrigger>
                                      <Info size={14} className='text-muted-foreground' />
                                    </TooltipTrigger>
                                    <TooltipContent
                                      side='right'
                                      className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                                    >
                                      How far inside the near (entry-side) edge of the zone the
                                      alert price sits. 5pt default means the alert is 5pt past the
                                      entry boundary into the zone; far edge sits at (width -
                                      offset) on the deep side.
                                    </TooltipContent>
                                  </Tooltip>
                                </TooltipProvider>
                              </div>
                              <div className='flex items-center gap-2'>
                                <Label path='htfmr.window_hr'>Setup window:</Label>
                                <input
                                  type='number'
                                  value={getHtfmr().window_hr}
                                  onChange={(e) =>
                                    updateHtfmr({ window_hr: Number(e.target.value) })}
                                  className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                  min={1}
                                  max={72}
                                />
                                <span className='text-sm text-muted-foreground'>hr</span>
                                <TooltipProvider delayDuration={200}>
                                  <Tooltip>
                                    <TooltipTrigger>
                                      <Info size={14} className='text-muted-foreground' />
                                    </TooltipTrigger>
                                    <TooltipContent
                                      side='right'
                                      className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                                    >
                                      Lifetime of a pending setup. After the LRCTAG / HTFPVTSWP
                                      alert fires, the state machine watches 1m bars for the
                                      tag-then-trigger pattern. If it doesn't happen inside this
                                      window the setup is dropped — no trade.
                                    </TooltipContent>
                                  </Tooltip>
                                </TooltipProvider>
                              </div>
                              <div className='flex items-center gap-2'>
                                <Label path='htfmr.fvg_overlap_lookback_hr'>FVG overlap:</Label>
                                <input
                                  type='number'
                                  step='0.5'
                                  value={getHtfmr().fvg_overlap_lookback_hr}
                                  onChange={(e) =>
                                    updateHtfmr({
                                      fvg_overlap_lookback_hr: Number(e.target.value),
                                    })}
                                  className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                  min={0}
                                  max={12}
                                />
                                <span className='text-sm text-muted-foreground'>hr</span>
                                <TooltipProvider delayDuration={200}>
                                  <Tooltip>
                                    <TooltipTrigger>
                                      <Info size={14} className='text-muted-foreground' />
                                    </TooltipTrigger>
                                    <TooltipContent
                                      side='right'
                                      className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                                    >
                                      Skip the HTFMR setup if a same-direction FVGREV alert fired in
                                      the trailing N hours. Prevents layering HTFMR on top of an
                                      active FVGREV trade in the same direction — the BT showed this
                                      combination systematically loses.
                                    </TooltipContent>
                                  </Tooltip>
                                </TooltipProvider>
                              </div>
                              <div className='flex items-center gap-2'>
                                <Label path='htfmr.source_dedup_window_min'>Source dedup:</Label>
                                <input
                                  type='number'
                                  value={getHtfmr().source_dedup_window_min}
                                  onChange={(e) =>
                                    updateHtfmr({
                                      source_dedup_window_min: Number(e.target.value),
                                    })}
                                  className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
                                  min={0}
                                  max={720}
                                />
                                <span className='text-sm text-muted-foreground'>min</span>
                                <TooltipProvider delayDuration={200}>
                                  <Tooltip>
                                    <TooltipTrigger>
                                      <Info size={14} className='text-muted-foreground' />
                                    </TooltipTrigger>
                                    <TooltipContent
                                      side='right'
                                      className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
                                    >
                                      At trigger time, skip opening a new HTFMR trade if a
                                      same-direction HTFMR trade was already opened in the last N
                                      minutes. Backtest peak: 180min. Wider window = fewer trades
                                      but higher PF; narrower window risks late-fire duplicates on
                                      the same underlying move.
                                    </TooltipContent>
                                  </Tooltip>
                                </TooltipProvider>
                              </div>
                            </div>
                          </div>
                        </div>
                      )}
                    </div>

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
                        <FvgrevWindowsEditor
                          windows={getFvgrevConfig().allowed_windows ?? []}
                          onChange={(allowed_windows) => updateFvgrevConfig({ allowed_windows })}
                        />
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
                        {
                          /* TP strategy: Key Level vs Fixed two-target.
                            Mutually exclusive — Pydantic validator rejects both-on. */
                        }
                        {(() => {
                          const tp = editedSettings.management.exit_settings!.take_profit!
                          const ftpOn = tp.fixed_twotp?.enabled === true
                          // Default to key_level when neither is on (legacy profiles)
                          const mode: 'key_level' | 'fixed_twotp' = ftpOn
                            ? 'fixed_twotp'
                            : 'key_level'
                          return (
                            <div className='flex items-center gap-4 pb-1 border-b border-muted'>
                              <span className='text-sm font-medium text-muted-foreground'>
                                TP target source:
                              </span>
                              <label className='flex items-center gap-1.5 text-sm'>
                                <input
                                  type='radio'
                                  name='tp-strategy'
                                  checked={mode === 'key_level'}
                                  onChange={() =>
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        take_profit: {
                                          ...tp,
                                          key_level: tp.key_level
                                            ? { ...tp.key_level, enabled: true }
                                            : {
                                              enabled: true,
                                              max_targets: 1,
                                              distribution: [100],
                                              min_target_spacing: 15,
                                            },
                                          fixed_twotp: tp.fixed_twotp
                                            ? { ...tp.fixed_twotp, enabled: false }
                                            : undefined,
                                        },
                                      },
                                    })}
                                  className='h-4 w-4'
                                />
                                Key Level
                              </label>
                              <label className='flex items-center gap-1.5 text-sm'>
                                <input
                                  type='radio'
                                  name='tp-strategy'
                                  checked={mode === 'fixed_twotp'}
                                  onChange={() =>
                                    updateManagement({
                                      exit_settings: {
                                        ...editedSettings.management.exit_settings,
                                        take_profit: {
                                          ...tp,
                                          key_level: tp.key_level
                                            ? { ...tp.key_level, enabled: false }
                                            : undefined,
                                          remainder: tp.remainder
                                            ? { ...tp.remainder, enabled: false }
                                            : undefined,
                                          fixed_twotp: tp.fixed_twotp ?? {
                                            enabled: true,
                                            tp1_pts: 100,
                                            tp1_qty: 1,
                                            tp2_pts: 100,
                                            tp2_qty: 1,
                                          },
                                        },
                                      },
                                    })}
                                  className='h-4 w-4'
                                />
                                Fixed two-target
                              </label>
                            </div>
                          )
                        })()}

                        {/* Min level distance (Key Level only) */}
                        {!editedSettings.management.exit_settings.take_profit.fixed_twotp?.enabled
                          && (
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
                          )}

                        {/* Key Level settings (shown only when Key Level mode is selected) */}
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

                        {/* Fallback TP (Key Level only — fixed_twotp doesn't scan for KL) */}
                        {!editedSettings.management.exit_settings.take_profit.fixed_twotp?.enabled
                          && (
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
                          )}

                        {/* Fixed two-target TP (when fixed_twotp mode is selected) */}
                        {editedSettings.management.exit_settings.take_profit.fixed_twotp?.enabled
                          && (() => {
                            const tp = editedSettings.management.exit_settings!.take_profit!
                            const ftp = tp.fixed_twotp!
                            const posQty = editedSettings.position?.quantity ?? 0
                            const qtySum = ftp.tp1_qty + ftp.tp2_qty
                            const qtyMismatch = posQty > 0 && qtySum !== posQty
                            const update = (patch: Partial<typeof ftp>) =>
                              updateManagement({
                                exit_settings: {
                                  ...editedSettings.management.exit_settings,
                                  take_profit: {
                                    ...tp,
                                    fixed_twotp: { ...ftp, ...patch },
                                  },
                                },
                              })
                            return (
                              <div className='space-y-2'>
                                <div className='flex items-center gap-2'>
                                  <Label path='management.exit_settings.take_profit.fixed_twotp.tp1_pts'>
                                    <span className='text-sm text-muted-foreground'>TP1:</span>
                                  </Label>
                                  <input
                                    type='number'
                                    min='1'
                                    step='1'
                                    value={ftp.tp1_pts}
                                    onChange={(e) =>
                                      update({
                                        tp1_pts: Math.max(1, parseFloat(e.target.value) || 60),
                                      })}
                                    className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                                  />
                                  <span className='text-sm text-muted-foreground'>pts ×</span>
                                  <input
                                    type='number'
                                    min='1'
                                    step='1'
                                    value={ftp.tp1_qty}
                                    onChange={(e) =>
                                      update({
                                        tp1_qty: Math.max(1, parseInt(e.target.value) || 1),
                                      })}
                                    className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                                  />
                                  <span className='text-sm text-muted-foreground'>contracts</span>
                                </div>
                                <div className='flex items-center gap-2'>
                                  <Label path='management.exit_settings.take_profit.fixed_twotp.tp2_pts'>
                                    <span className='text-sm text-muted-foreground'>TP2:</span>
                                  </Label>
                                  <input
                                    type='number'
                                    min='1'
                                    step='1'
                                    value={ftp.tp2_pts}
                                    onChange={(e) =>
                                      update({
                                        tp2_pts: Math.max(1, parseFloat(e.target.value) || 100),
                                      })}
                                    className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                                  />
                                  <span className='text-sm text-muted-foreground'>pts ×</span>
                                  <input
                                    type='number'
                                    min='1'
                                    step='1'
                                    value={ftp.tp2_qty}
                                    onChange={(e) =>
                                      update({
                                        tp2_qty: Math.max(1, parseInt(e.target.value) || 1),
                                      })}
                                    className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                                  />
                                  <span className='text-sm text-muted-foreground'>contracts</span>
                                </div>
                                {qtyMismatch && (
                                  <div className='text-xs text-amber-600 dark:text-amber-400'>
                                    TP1 qty + TP2 qty = {qtySum} but position quantity is {posQty}.
                                    {qtySum < posQty
                                      && " Remaining contracts won't have a take-profit target."}
                                    {qtySum > posQty
                                      && ' Targets exceed position size — extras will be ignored.'}
                                  </div>
                                )}
                                <div className='text-xs text-muted-foreground'>
                                  Bypasses key-level scanning. SL falls back to{' '}
                                  <code>stop_loss.initial</code>.
                                </div>
                              </div>
                            )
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

function FvgrevWindowsEditor(
  { windows, onChange }: { windows: TimeWindow[]; onChange: (next: TimeWindow[]) => void },
) {
  const update = (idx: number, patch: Partial<TimeWindow>) => {
    const next = windows.map((w, i) => (i === idx ? { ...w, ...patch } : w))
    onChange(next)
  }
  const remove = (idx: number) => onChange(windows.filter((_, i) => i !== idx))
  const add = () => onChange([...windows, { enabled: true, start: '07:30', end: '13:00' }])

  return (
    <div className='ml-7 space-y-2'>
      <div className='flex items-center gap-2 text-xs text-muted-foreground'>
        <span>Allowed windows (PT). Start &gt; End wraps past midnight. Empty = all hours.</span>
        <TooltipProvider delayDuration={200}>
          <Tooltip>
            <TooltipTrigger>
              <Info size={12} />
            </TooltipTrigger>
            <TooltipContent
              side='right'
              className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
            >
              <p>
                FVGREV alerts firing outside any enabled window are skipped (badge: "Outside Allowed
                Window"). Bounds are inclusive HH:MM. If Start &gt; End the window wraps past
                midnight (e.g. 06:30 → 04:59 blocks only 05:00-06:29 PT).
              </p>
            </TooltipContent>
          </Tooltip>
        </TooltipProvider>
      </div>
      {windows.map((w, idx) => (
        <div key={idx} className='flex items-center gap-2 flex-wrap'>
          <input
            type='checkbox'
            checked={w.enabled ?? true}
            onChange={(e) => update(idx, { enabled: e.target.checked })}
            className='h-4 w-4'
            title={w.enabled === false ? 'Disabled (persists but ignored)' : 'Enabled'}
          />
          <input
            type='time'
            value={w.start}
            onChange={(e) => update(idx, { start: e.target.value })}
            className='w-24 px-1 py-1 border rounded-md bg-background text-sm'
          />
          <span className='text-xs text-muted-foreground'>to</span>
          <input
            type='time'
            value={w.end}
            onChange={(e) => update(idx, { end: e.target.value })}
            className='w-24 px-1 py-1 border rounded-md bg-background text-sm'
          />
          <input
            type='text'
            value={w.label ?? ''}
            placeholder='label (optional)'
            onChange={(e) => update(idx, { label: e.target.value || undefined })}
            className='flex-1 min-w-[120px] px-2 py-1 border rounded-md bg-background text-xs'
          />
          <Button
            size='sm'
            variant='ghost'
            onClick={() => remove(idx)}
            title='Remove window'
            className='h-8 w-8 p-0'
          >
            <Trash2 size={14} />
          </Button>
        </div>
      ))}
      <Button size='sm' variant='outline' onClick={add} className='h-7 text-xs'>
        <Plus size={12} className='mr-1' />
        Add window
      </Button>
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
