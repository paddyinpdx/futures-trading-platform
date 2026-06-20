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
import {
  DEFAULT_EMATAG_EXIT,
  DEFAULT_EMATAG_REGIME_GATE,
  DEFAULT_FVGCBO_EXIT,
  DEFAULT_FVGREV_EXIT,
  DEFAULT_HTFPVTSWP_EXIT,
  DEFAULT_LRCTAG_EXIT,
  DEFAULT_STALE_BE,
  hasEnabledTradeSource,
  normalizeProfileExits,
} from '@/lib/profileExits'
import { useSystemStore } from '@/stores/useSystemStore'
import type {
  DirectionalBias,
  DirectionPolicy,
  EMATagAlertConfig,
  EMATagRegimeGateSettings,
  ExitSettings,
  FVGCBOAlertTypeConfig,
  FVGREVAlertTypeConfig,
  HTFPVTSWPAlertConfig,
  LRCTAGAlertConfig,
  StaleTradeBESettings,
  StopLossSettings,
  TakeProfitSettings,
  TimeWindow,
} from '@/types/profile'
import { AlertTriangle, Check, ChevronDown, Copy, Info, Play, Plus, Trash2 } from 'lucide-react'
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
      settings.position.ticker = 'MES'
      migrated = true
    }

    // Materialize the always-required per-source SL/TP defaults so a profile
    // last saved without them (or with only an optional add-on touched) doesn't
    // silently persist a null stop/take-profit.
    if (normalizeProfileExits(settings)) migrated = true

    setEditedSettings(settings)
    setHasChanges(migrated) // Mark dirty if settings were migrated/normalized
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

    // Mirror the backend invariant (ProfileSettings.at_least_one_pathway_enabled)
    // so the operator gets a clear message instead of a raw HTTP 422 dump when
    // every trade-opening source is unchecked.
    if (!hasEnabledTradeSource(editedSettings)) {
      toast.error(
        'Enable at least one trade source (FVGREV, FVGCBO, LRCTAG, HTFPVTSWP, or EMATAG) before saving.',
      )
      return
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

  const updateDirectionalBias = (patch: Partial<DirectionalBias>) => {
    const current = editedSettings?.management.directional_bias
    updateManagement({
      directional_bias: {
        enabled: current?.enabled ?? false,
        long: current?.long ?? 'auto',
        short: current?.short ?? 'auto',
        ...patch,
      },
    })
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
  const positionQty = editedSettings.position?.quantity ?? 0
  const alertTypes = editedSettings.qualification.alert_types

  const getAlertTypeEnabled = (
    alertType: 'fvgrev' | 'fvgcbo' | 'lrctag' | 'htfpvtswp' | 'ematag',
  ): boolean => {
    const config = alertTypes?.[alertType]
    if (config === undefined) return false
    if (typeof config === 'boolean') return config
    return config?.enabled ?? false
  }

  // Per-source config getters/updaters. Each trade-opening source fully owns its
  // entry windows, exit_settings, and direction-change close row under
  // qualification.alert_types.<source>.
  const getFvgrev = (): FVGREVAlertTypeConfig => {
    const c = alertTypes?.fvgrev
    return typeof c === 'object' && c !== null ? c : { enabled: false }
  }
  const getFvgcbo = (): FVGCBOAlertTypeConfig => {
    const c = alertTypes?.fvgcbo
    return typeof c === 'object' && c !== null ? c : { enabled: false }
  }
  const getLrctag = (): LRCTAGAlertConfig => alertTypes?.lrctag ?? { enabled: false }
  const getHtfpvtswp = (): HTFPVTSWPAlertConfig => alertTypes?.htfpvtswp ?? { enabled: false }
  const getEmatag = (): EMATagAlertConfig => alertTypes?.ematag ?? { enabled: false }

  const updateFvgrev = (u: Partial<FVGREVAlertTypeConfig>) =>
    updateQualification({ alert_types: { ...alertTypes, fvgrev: { ...getFvgrev(), ...u } } })
  const updateFvgcbo = (u: Partial<FVGCBOAlertTypeConfig>) =>
    updateQualification({ alert_types: { ...alertTypes, fvgcbo: { ...getFvgcbo(), ...u } } })
  const updateLrctag = (u: Partial<LRCTAGAlertConfig>) =>
    updateQualification({ alert_types: { ...alertTypes, lrctag: { ...getLrctag(), ...u } } })
  const updateHtfpvtswp = (u: Partial<HTFPVTSWPAlertConfig>) =>
    updateQualification({ alert_types: { ...alertTypes, htfpvtswp: { ...getHtfpvtswp(), ...u } } })
  const updateEmatag = (u: Partial<EMATagAlertConfig>) =>
    updateQualification({ alert_types: { ...alertTypes, ematag: { ...getEmatag(), ...u } } })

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
                  <PathTip path='position.ticker'>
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
                  </PathTip>
                  <span className='text-muted-foreground self-center'>up to</span>
                  <PathTip path='position.quantity'>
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
                  </PathTip>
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
                    title='Live-only per-direction policy. Block the counter-bias direction, or require approval for it, while the favored direction trades automatically. A block speaks and sends a push so you know the setting is on. Ignored in backtests.'
                  >
                    <div className='flex items-center gap-2'>
                      <input
                        type='checkbox'
                        id='directional_bias_enabled'
                        checked={editedSettings.management.directional_bias?.enabled ?? false}
                        onChange={(e) => updateDirectionalBias({ enabled: e.target.checked })}
                        className='h-4 w-4'
                      />
                      <Label
                        htmlFor='directional_bias_enabled'
                        path='management.directional_bias.enabled'
                      >
                        Directional Bias
                      </Label>
                    </div>
                    {editedSettings.management.directional_bias?.enabled && (
                      <div className='ml-6 flex items-center gap-4 flex-wrap'>
                        {(['long', 'short'] as const).map((dir) => (
                          <div key={dir} className='flex items-center gap-1'>
                            <Label
                              path={`management.directional_bias.${dir}`}
                              className='text-xs'
                            >
                              {dir === 'long' ? 'Long:' : 'Short:'}
                            </Label>
                            <select
                              value={editedSettings.management.directional_bias?.[dir] ?? 'auto'}
                              onChange={(e) =>
                                updateDirectionalBias({ [dir]: e.target.value as DirectionPolicy })}
                              className='px-2 py-1 border rounded-md bg-background text-sm'
                            >
                              <option value='auto'>Auto</option>
                              <option value='approval'>Approval</option>
                              <option value='block'>Block</option>
                            </select>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                  <div
                    className='flex flex-col gap-2'
                    title={'During these PT hours (live only), every trade that would otherwise open automatically is held as a pending_approval trade you must approve before it goes to IBKR. A blanket, time-boxed gate — direction-agnostic.\n\nComposes with Directional Bias (directional, always-on):\n• A bias "approval" side already needs approval at all hours — the window just adds to it.\n• A bias "block" side is skipped at all hours — the window never applies.\n• So the window’s real job is catching the favored/auto side during the hours you want eyes on everything.\n\nIgnored in backtests.'}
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
                        Approval Required Window (time-boxed, all directions)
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

              {
                /* Trade-opening sources. Three peer panels (FVGREV, LRCTAG,
                  HTFPVTSWP), each fully owning its entry windows, exit settings,
                  gates, and direction-change close row. Own-source opposing
                  closure is hardcoded; the checkboxes name the OTHER sources this
                  one may also close. Precedence default: LRCTAG > HTFPVTSWP >
                  FVGREV. */
              }
              <Section title='Trade Sources'>
                <p className='text-sm text-muted-foreground'>
                  Each source owns its entry windows, exit settings, and which opposing trades it
                  closes. At least one source must be enabled.
                </p>
                <div className='space-y-4'>
                  {/* FVGREV */}
                  <SourcePanel
                    title='FVGREV'
                    subtitle='FVG zone reversal'
                    enabled={getAlertTypeEnabled('fvgrev')}
                    onToggle={(v) => updateFvgrev({ enabled: v })}
                    enablePath='qualification.alert_types.fvgrev.enabled'
                    info='Stale-Trade BE defaults ON for FVGREV (ON session: stop → BE if not +35 pts within 60 min).'
                  >
                    <WindowsEditor
                      windows={getFvgrev().allowed_windows ?? []}
                      onChange={(allowed_windows) => updateFvgrev({ allowed_windows })}
                      pathPrefix='qualification.alert_types.fvgrev.allowed_windows'
                    />
                    <CloseMatrix
                      sourceLabel='FVGREV'
                      options={[
                        {
                          id: 'fvgrev_closes_lrctag',
                          label: 'LRCTAG',
                          path: 'qualification.alert_types.fvgrev.closes_lrctag',
                          checked: getFvgrev().closes_lrctag ?? false,
                          onChange: (v) => updateFvgrev({ closes_lrctag: v }),
                        },
                        {
                          id: 'fvgrev_closes_htfpvtswp',
                          label: 'HTFPVTSWP',
                          path: 'qualification.alert_types.fvgrev.closes_htfpvtswp',
                          checked: getFvgrev().closes_htfpvtswp ?? false,
                          onChange: (v) => updateFvgrev({ closes_htfpvtswp: v }),
                        },
                        {
                          id: 'fvgrev_closes_ematag',
                          label: 'EMATAG',
                          path: 'qualification.alert_types.fvgrev.closes_ematag',
                          checked: getFvgrev().closes_ematag ?? false,
                          onChange: (v) => updateFvgrev({ closes_ematag: v }),
                        },
                      ]}
                    />
                    <ExitSettingsEditor
                      value={getFvgrev().exit_settings ?? {}}
                      onChange={(exit_settings) => updateFvgrev({ exit_settings })}
                      pathPrefix='qualification.alert_types.fvgrev.exit_settings'
                      positionQty={positionQty}
                      defaults={DEFAULT_FVGREV_EXIT}
                    />
                  </SourcePanel>

                  {
                    /* FVGCBO — no close-row panel: FVGREV+FVGCBO are one
                  single-directional FVG book (each always closes the other,
                  hardcoded) and FVGCBO mirrors FVGREV's HTF-yield row. */
                  }
                  <SourcePanel
                    title='FVGCBO'
                    subtitle='FVG compression-breakout continuation'
                    enabled={getAlertTypeEnabled('fvgcbo')}
                    onToggle={(v) => updateFvgcbo({ enabled: v })}
                    enablePath='qualification.alert_types.fvgcbo.enabled'
                    info='Continuation/momentum entry (peer of FVGREV). FVGREV + FVGCBO form one single-directional FVG book; FVGCBO mirrors FVGREV’s HTF close-precedence row. Default off — forward-test first.'
                  >
                    <WindowsEditor
                      windows={getFvgcbo().allowed_windows ?? []}
                      onChange={(allowed_windows) => updateFvgcbo({ allowed_windows })}
                      pathPrefix='qualification.alert_types.fvgcbo.allowed_windows'
                    />
                    <ExitSettingsEditor
                      value={getFvgcbo().exit_settings ?? {}}
                      onChange={(exit_settings) => updateFvgcbo({ exit_settings })}
                      pathPrefix='qualification.alert_types.fvgcbo.exit_settings'
                      positionQty={positionQty}
                      defaults={DEFAULT_FVGCBO_EXIT}
                    />
                  </SourcePanel>

                  {
                    /* EMATAG — native detector: entry dials + HTF regime gate, and
                  an exit with NO fixed TP (rides the 8/21 cross or EOD). */
                  }
                  <SourcePanel
                    title='EMATAG'
                    subtitle='5m EMA-tag trend-continuation'
                    enabled={getAlertTypeEnabled('ematag')}
                    onToggle={(v) => updateEmatag({ enabled: v })}
                    enablePath='qualification.alert_types.ematag.enabled'
                    info='Native detector (no TradingView indicator). Enters WITH the trend when price tags the 5m 21-EMA (or the 8-EMA on steep trends) in a hard trend; rides to the 8/21-EMA cross or EOD with a wide backstop SL and no fixed TP. Default off — forward-test first.'
                  >
                    <WindowsEditor
                      windows={getEmatag().allowed_windows ?? []}
                      onChange={(allowed_windows) => updateEmatag({ allowed_windows })}
                      pathPrefix='qualification.alert_types.ematag.allowed_windows'
                    />
                    <EmaTagDetection value={getEmatag()} onChange={updateEmatag} />
                    <EmaTagRegimeGate
                      value={getEmatag().regime_gate}
                      onChange={(regime_gate) => updateEmatag({ regime_gate })}
                    />
                    <CloseMatrix
                      sourceLabel='EMATAG'
                      options={[
                        {
                          id: 'ematag_closes_fvgrev',
                          label: 'FVGREV',
                          path: 'qualification.alert_types.ematag.closes_fvgrev',
                          checked: getEmatag().closes_fvgrev ?? false,
                          onChange: (v) => updateEmatag({ closes_fvgrev: v }),
                        },
                        {
                          id: 'ematag_closes_lrctag',
                          label: 'LRCTAG',
                          path: 'qualification.alert_types.ematag.closes_lrctag',
                          checked: getEmatag().closes_lrctag ?? false,
                          onChange: (v) => updateEmatag({ closes_lrctag: v }),
                        },
                        {
                          id: 'ematag_closes_htfpvtswp',
                          label: 'HTFPVTSWP',
                          path: 'qualification.alert_types.ematag.closes_htfpvtswp',
                          checked: getEmatag().closes_htfpvtswp ?? false,
                          onChange: (v) => updateEmatag({ closes_htfpvtswp: v }),
                        },
                      ]}
                    />
                    <ExitSettingsEditor
                      value={getEmatag().exit_settings ?? {}}
                      onChange={(exit_settings) => updateEmatag({ exit_settings })}
                      pathPrefix='qualification.alert_types.ematag.exit_settings'
                      positionQty={positionQty}
                      defaults={DEFAULT_EMATAG_EXIT}
                    />
                  </SourcePanel>

                  {/* LRCTAG */}
                  <SourcePanel
                    title='LRCTAG'
                    subtitle='linreg σ-band mean-reversion'
                    enabled={getAlertTypeEnabled('lrctag')}
                    onToggle={(v) => updateLrctag({ enabled: v })}
                    enablePath='qualification.alert_types.lrctag.enabled'
                    info='Confirmed in-Pine. Default OFF until forward-tested.'
                    defaultOpen={false}
                  >
                    <WindowsEditor
                      windows={getLrctag().allowed_windows ?? []}
                      onChange={(allowed_windows) => updateLrctag({ allowed_windows })}
                      pathPrefix='qualification.alert_types.lrctag.allowed_windows'
                    />
                    <HtfGates
                      fvgOverlapHr={getLrctag().fvg_overlap_lookback_hr ?? 2}
                      dedupMin={getLrctag().source_dedup_window_min ?? 180}
                      onChange={(u) => updateLrctag(u)}
                      pathPrefix='qualification.alert_types.lrctag'
                    />
                    <CloseMatrix
                      sourceLabel='LRCTAG'
                      options={[
                        {
                          id: 'lrctag_closes_fvgrev',
                          label: 'FVGREV',
                          path: 'qualification.alert_types.lrctag.closes_fvgrev',
                          checked: getLrctag().closes_fvgrev ?? true,
                          onChange: (v) => updateLrctag({ closes_fvgrev: v }),
                        },
                        {
                          id: 'lrctag_closes_htfpvtswp',
                          label: 'HTFPVTSWP',
                          path: 'qualification.alert_types.lrctag.closes_htfpvtswp',
                          checked: getLrctag().closes_htfpvtswp ?? true,
                          onChange: (v) => updateLrctag({ closes_htfpvtswp: v }),
                        },
                      ]}
                    />
                    <ExitSettingsEditor
                      value={getLrctag().exit_settings ?? {}}
                      onChange={(exit_settings) => updateLrctag({ exit_settings })}
                      pathPrefix='qualification.alert_types.lrctag.exit_settings'
                      positionQty={positionQty}
                      defaults={DEFAULT_LRCTAG_EXIT}
                    />
                  </SourcePanel>

                  {/* HTFPVTSWP */}
                  <SourcePanel
                    title='HTFPVTSWP'
                    subtitle='HTF pivot-sweep mean-reversion'
                    enabled={getAlertTypeEnabled('htfpvtswp')}
                    onToggle={(v) => updateHtfpvtswp({ enabled: v })}
                    enablePath='qualification.alert_types.htfpvtswp.enabled'
                    info='Confirmed in-Pine. Default OFF until forward-tested.'
                    defaultOpen={false}
                  >
                    <WindowsEditor
                      windows={getHtfpvtswp().allowed_windows ?? []}
                      onChange={(allowed_windows) => updateHtfpvtswp({ allowed_windows })}
                      pathPrefix='qualification.alert_types.htfpvtswp.allowed_windows'
                    />
                    <HtfGates
                      fvgOverlapHr={getHtfpvtswp().fvg_overlap_lookback_hr ?? 2}
                      dedupMin={getHtfpvtswp().source_dedup_window_min ?? 180}
                      onChange={(u) => updateHtfpvtswp(u)}
                      pathPrefix='qualification.alert_types.htfpvtswp'
                    />
                    <CloseMatrix
                      sourceLabel='HTFPVTSWP'
                      options={[
                        {
                          id: 'htfpvtswp_closes_fvgrev',
                          label: 'FVGREV',
                          path: 'qualification.alert_types.htfpvtswp.closes_fvgrev',
                          checked: getHtfpvtswp().closes_fvgrev ?? true,
                          onChange: (v) => updateHtfpvtswp({ closes_fvgrev: v }),
                        },
                        {
                          id: 'htfpvtswp_closes_lrctag',
                          label: 'LRCTAG',
                          path: 'qualification.alert_types.htfpvtswp.closes_lrctag',
                          checked: getHtfpvtswp().closes_lrctag ?? false,
                          onChange: (v) => updateHtfpvtswp({ closes_lrctag: v }),
                        },
                      ]}
                    />
                    <ExitSettingsEditor
                      value={getHtfpvtswp().exit_settings ?? {}}
                      onChange={(exit_settings) => updateHtfpvtswp({ exit_settings })}
                      pathPrefix='qualification.alert_types.htfpvtswp.exit_settings'
                      positionQty={positionQty}
                      defaults={DEFAULT_HTFPVTSWP_EXIT}
                    />
                  </SourcePanel>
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

// One trade-opening source: a collapsible panel with its own enable toggle.
function SourcePanel(
  { title, subtitle, enabled, onToggle, enablePath, info, defaultOpen = true, children }: {
    title: string
    subtitle?: string
    enabled: boolean
    onToggle: (v: boolean) => void
    enablePath: string
    info?: string
    defaultOpen?: boolean
    children: React.ReactNode
  },
) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className='border rounded-lg overflow-hidden'>
      <div className='flex items-center gap-3 p-3 bg-muted/30'>
        <button
          type='button'
          onClick={() => setOpen((o) => !o)}
          className='text-muted-foreground hover:text-foreground'
          title={open ? 'Collapse' : 'Expand'}
        >
          <ChevronDown size={16} className={open ? '' : '-rotate-90'} />
        </button>
        <input
          type='checkbox'
          checked={enabled}
          onChange={(e) => onToggle(e.target.checked)}
          className='h-4 w-4'
        />
        <Label path={enablePath} className='font-semibold text-base'>{title}</Label>
        {subtitle && <span className='text-xs text-muted-foreground'>{subtitle}</span>}
        {info && (
          <TooltipProvider delayDuration={200}>
            <Tooltip>
              <TooltipTrigger>
                <Info size={14} className='text-muted-foreground' />
              </TooltipTrigger>
              <TooltipContent
                side='right'
                className='max-w-sm text-sm bg-blue-600 text-white border-blue-600'
              >
                {info}
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
        )}
      </div>
      {open && <div className='p-4 space-y-4'>{children}</div>}
    </div>
  )
}

// Inline direction-change close matrix. Own-source opposing closure is hardcoded
// (not shown); these checkboxes name the OTHER sources this one may also close.
function CloseMatrix(
  { sourceLabel, options }: {
    sourceLabel: string
    options: Array<
      { id: string; label: string; path: string; checked: boolean; onChange: (v: boolean) => void }
    >
  },
) {
  return (
    <div className='space-y-1'>
      <div className='text-sm text-muted-foreground'>
        {sourceLabel} may also close opposing:
      </div>
      <div className='flex items-center gap-5 pl-3'>
        {options.map((o) => (
          <div key={o.id} className='flex items-center gap-1.5'>
            <input
              type='checkbox'
              id={o.id}
              checked={o.checked}
              onChange={(e) => o.onChange(e.target.checked)}
              className='h-4 w-4'
            />
            <Label htmlFor={o.id} path={o.path} className='text-sm'>{o.label}</Label>
          </div>
        ))}
      </div>
      <div className='text-xs text-muted-foreground/70 pl-3'>
        Always closes its own opposing trades.
      </div>
    </div>
  )
}

// The two DB-bound entry gates kept in Keryx for HTF mean-reversion sources.
function HtfGates(
  { fvgOverlapHr, dedupMin, onChange, pathPrefix }: {
    fvgOverlapHr: number
    dedupMin: number
    onChange: (u: { fvg_overlap_lookback_hr?: number; source_dedup_window_min?: number }) => void
    pathPrefix: string
  },
) {
  return (
    <div className='flex flex-col gap-2'>
      <div className='flex items-center gap-2'>
        <Label path={`${pathPrefix}.fvg_overlap_lookback_hr`}>FVG overlap:</Label>
        <input
          type='number'
          step='0.5'
          min={0}
          max={12}
          value={fvgOverlapHr}
          onChange={(e) => onChange({ fvg_overlap_lookback_hr: Number(e.target.value) })}
          className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
        />
        <span className='text-sm text-muted-foreground'>
          hr — skip if a same-direction FVGREV fired in the trailing window
        </span>
      </div>
      <div className='flex items-center gap-2'>
        <Label path={`${pathPrefix}.source_dedup_window_min`}>Source dedup:</Label>
        <input
          type='number'
          min={0}
          max={720}
          value={dedupMin}
          onChange={(e) => onChange({ source_dedup_window_min: Number(e.target.value) })}
          className='w-20 px-1 py-1 border rounded-md bg-background text-sm'
        />
        <span className='text-sm text-muted-foreground'>
          min — skip if a same-direction LRCTAG/HTFPVTSWP trade opened recently
        </span>
      </div>
    </div>
  )
}

type EMATagNumericKey =
  | 'slope_pts'
  | 'slope_lookback_bars'
  | 'tag_dist'
  | 'ema8_slope_tol'
  | 'steep_slope_pts'
  | 'cooldown_min'

const EMATAG_DETECTION_FIELDS: Array<
  { key: EMATagNumericKey; label: string; def: number; step: number; min: number; suffix: string }
> = [
  {
    key: 'slope_pts',
    label: 'Trend slope',
    def: 50,
    step: 5,
    min: 0,
    suffix: 'min |5m 21-EMA slope| over the lookback (hard trend)',
  },
  {
    key: 'slope_lookback_bars',
    label: 'Slope lookback',
    def: 6,
    step: 1,
    min: 1,
    suffix: '5m bars for the 21-EMA slope (6 = 30 min)',
  },
  {
    key: 'tag_dist',
    label: 'Tag distance',
    def: 20,
    step: 1,
    min: 0,
    suffix: 'pts — within this of the EMA counts as a tag',
  },
  {
    key: 'ema8_slope_tol',
    label: '8-EMA slope tol',
    def: 10,
    step: 1,
    min: 0,
    suffix: 'pts the 8-EMA may slope against the trend',
  },
  {
    key: 'steep_slope_pts',
    label: 'Steep slope',
    def: 80,
    step: 5,
    min: 0,
    suffix: 'pts — tag the 8-EMA instead of the 21 (0 = off)',
  },
  {
    key: 'cooldown_min',
    label: 'Cooldown',
    def: 60,
    step: 5,
    min: 0,
    suffix: 'min between EMATAG entries',
  },
]

// EMATAG's entry-detection dials — the only source with native detection inputs.
// Modeled on HtfGates (labeled numeric fields, each with its own PathTip).
function EmaTagDetection(
  { value, onChange }: {
    value: EMATagAlertConfig
    onChange: (u: Partial<EMATagAlertConfig>) => void
  },
) {
  return (
    <div className='space-y-2 border-t pt-3'>
      <div className='text-sm font-semibold text-muted-foreground'>Detection</div>
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <span className='inline-flex items-center gap-1.5 text-xs text-orange-500 cursor-help'>
              <AlertTriangle size={13} className='shrink-0' />
              Do not use backtest setting overrides for these — edit + re-prime instead
            </span>
          </TooltipTrigger>
          <TooltipContent
            side='top'
            className='max-w-xs bg-blue-600 text-white border-blue-600 text-xs'
          >
            <span className='flex items-start gap-1.5'>
              <AlertTriangle size={13} className='shrink-0 mt-0.5' />
              <span>
                These EMATAG <strong>detection</strong>{' '}
                dials are baked into the primed alert batch, so a backtest{' '}
                <code>settings_override</code>{' '}
                on them is silently ignored — a backfill backtest replays alerts primed from THIS
                profile. To test a different value, change it here, save, then re-prime via{' '}
                <code>/backfill-ematag</code>{' '}
                before backtesting. (The Regime Gate below is exempt — it's a qualify-time filter
                that does respond to overrides.)
              </span>
            </span>
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
      {EMATAG_DETECTION_FIELDS.map((f) => (
        <div key={f.key} className='flex items-center gap-2'>
          <Label
            path={`qualification.alert_types.ematag.${f.key}`}
            className='text-sm text-muted-foreground min-w-[8rem]'
          >
            {f.label}
          </Label>
          <input
            type='number'
            step={f.step}
            min={f.min}
            value={(value[f.key] as number | undefined) ?? f.def}
            onChange={(e) =>
              onChange(
                { [f.key]: Math.max(f.min, numOr(e.target.value, f.def)) } as Partial<
                  EMATagAlertConfig
                >,
              )}
            className={`w-20 ${NUM_FIELD_CLS}`}
          />
          <span className='text-sm text-muted-foreground'>{f.suffix}</span>
        </div>
      ))}
    </div>
  )
}

// EMATAG's higher-TF regime gate (4H-200-SMA slope) — the validated headline
// filter. Enable toggle + 4 fields; fields render only when enabled.
function EmaTagRegimeGate(
  { value, onChange }: {
    value?: EMATagRegimeGateSettings
    onChange: (next: EMATagRegimeGateSettings) => void
  },
) {
  const rg: EMATagRegimeGateSettings = value ?? DEFAULT_EMATAG_REGIME_GATE
  const patch = (p: Partial<EMATagRegimeGateSettings>) => onChange({ ...rg, ...p })
  const prefix = 'qualification.alert_types.ematag.regime_gate'
  return (
    <div className='space-y-2 border-t pt-3'>
      <div className='flex items-center gap-2'>
        <input
          type='checkbox'
          checked={rg.enabled}
          onChange={(e) => patch({ enabled: e.target.checked })}
          className='h-4 w-4'
        />
        <Label path={`${prefix}.enabled`} className='text-sm font-semibold text-muted-foreground'>
          Regime Gate
        </Label>
        <span className='text-xs text-muted-foreground'>
          allow EMATAG only when the HTF is trending
        </span>
      </div>
      {rg.enabled && (
        <div className='ml-7 flex items-center gap-2 flex-wrap'>
          <span className='text-sm text-muted-foreground'>Allow when the</span>
          <PathTip path={`${prefix}.sma_period`}>
            <input
              type='number'
              min='2'
              value={rg.sma_period}
              onChange={(e) =>
                patch({
                  sma_period: Math.max(
                    2,
                    parseInt(e.target.value) || DEFAULT_EMATAG_REGIME_GATE.sma_period,
                  ),
                })}
              className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
            />
          </PathTip>
          <span className='text-sm text-muted-foreground'>-SMA on the</span>
          <PathTip path={`${prefix}.sma_timeframe`}>
            <input
              type='text'
              value={rg.sma_timeframe}
              onChange={(e) => patch({ sma_timeframe: e.target.value })}
              className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
            />
          </PathTip>
          <span className='text-sm text-muted-foreground'>slopes ≥</span>
          <PathTip path={`${prefix}.min_slope_pts`}>
            <input
              type='number'
              min='0'
              value={rg.min_slope_pts}
              onChange={(e) =>
                patch({
                  min_slope_pts: Math.max(
                    0,
                    numOr(e.target.value, DEFAULT_EMATAG_REGIME_GATE.min_slope_pts),
                  ),
                })}
              className={`w-16 ${NUM_FIELD_CLS}`}
            />
          </PathTip>
          <span className='text-sm text-muted-foreground'>pts over</span>
          <PathTip path={`${prefix}.slope_lookback_bars`}>
            <input
              type='number'
              min='1'
              value={rg.slope_lookback_bars}
              onChange={(e) =>
                patch({
                  slope_lookback_bars: Math.max(
                    1,
                    parseInt(e.target.value) || DEFAULT_EMATAG_REGIME_GATE.slope_lookback_bars,
                  ),
                })}
              className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
            />
          </PathTip>
          <span className='text-sm text-muted-foreground'>bars</span>
        </div>
      )}
    </div>
  )
}

// Reusable per-source exit editor: stop loss (+ tighter, + move-to on TP1),
// take profit (key-level scan vs fixed two-target), and stale-trade BE.
// Plain signed number field — native spinner hidden so it's a clean box you type
// into. The stop ratchets accept +/- (+ = stop in profit, - = stop in loss).
const NUM_FIELD_CLS = 'px-2 py-1.5 border rounded bg-background text-sm [appearance:textfield] '
  + '[&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none'

// parseFloat that preserves a typed 0 and negatives — `parseFloat(s) || fb` turns
// 0 into the fallback, which would break breakeven (0) and loss-side (-) entry.
const numOr = (s: string, fb: number): number => {
  const n = parseFloat(s)
  return Number.isNaN(n) ? fb : n
}

function ExitSettingsEditor(
  { value, onChange, pathPrefix, positionQty, defaults }: {
    value: ExitSettings
    onChange: (next: ExitSettings) => void
    pathPrefix: string
    positionQty: number
    defaults: ExitSettings
  },
) {
  // Render sections off the SAME source-of-truth as normalizeProfileExits: a source
  // shows the TP / ema_cross controls iff its defaults carry that shape. So EMATAG
  // (no take_profit default, has ema_cross) hides TP and shows the cross exit, with
  // no per-call-site flags to drift out of sync with the persistence path.
  const showTakeProfit = defaults.take_profit != null
  const showEmaCross = defaults.ema_cross != null
  const sl = value.stop_loss
  // SL and TP are always present — every IBKR bracket requires a protective stop
  // and a take-profit. Fall back to this source's smart defaults so the controls
  // render with sensible values even on a freshly-built config.
  const slInitial = sl?.initial ?? defaults.stop_loss?.initial ?? 50
  const tp: TakeProfitSettings = value.take_profit ?? defaults.take_profit
    ?? { min_level_distance_points: 20 }
  const defaultFixedTwoTp = defaults.take_profit?.fixed_twotp
    ?? { enabled: true, tp1_pts: 100, tp1_qty: 1, tp2_pts: 100, tp2_qty: 1 }
  const stale = value.time_based?.stale_trade_be

  const patchSL = (patch: Partial<StopLossSettings>) =>
    onChange({ ...value, stop_loss: { ...sl, ...patch } })
  const patchTP = (patch: Partial<TakeProfitSettings>) =>
    onChange({ ...value, take_profit: { ...tp, ...patch } })
  const setStale = (next: StaleTradeBESettings | null) =>
    onChange({
      ...value,
      time_based: {
        ...(value.time_based ?? { enabled: true }),
        enabled: true,
        stale_trade_be: next,
      },
    })
  const patchStale = (patch: Partial<StaleTradeBESettings>) =>
    setStale({ ...(stale ?? DEFAULT_STALE_BE), ...patch })

  return (
    <div className='space-y-3 border-t pt-3'>
      <div className='text-sm font-semibold text-muted-foreground'>Exit Settings</div>

      {/* Stop Loss — always present (every IBKR bracket requires a protective stop). */}
      <div className='flex items-center gap-3 min-h-[32px]'>
        <Label
          path={`${pathPrefix}.stop_loss.initial`}
          className='text-sm font-medium text-muted-foreground'
        >
          Stop Loss:
        </Label>
        <input
          type='number'
          value={slInitial}
          onChange={(e) => patchSL({ initial: Math.max(0, numOr(e.target.value, slInitial)) })}
          className={`w-20 ${NUM_FIELD_CLS}`}
          min='0'
        />
        <span className='text-sm text-muted-foreground'>pts against trade</span>
      </div>

      {/* Tighter stop */}
      <div className='flex items-center gap-2'>
        <input
          type='checkbox'
          checked={sl?.tighter?.enabled ?? false}
          onChange={(e) =>
            patchSL({
              tighter: {
                enabled: e.target.checked,
                stop_points: sl?.tighter?.stop_points ?? 5,
                trigger_points: sl?.tighter?.trigger_points ?? 15,
              },
            })}
          className='h-4 w-4'
        />
        {sl?.tighter?.enabled
          ? (
            <>
              <Label path={`${pathPrefix}.stop_loss.tighter`}>Move stop to</Label>
              <PathTip path={`${pathPrefix}.stop_loss.tighter.stop_points`}>
                <input
                  type='number'
                  title='+ = stop in profit · 0 = breakeven · − = stop in loss'
                  value={sl.tighter?.stop_points ?? 5}
                  onChange={(e) =>
                    patchSL({
                      tighter: {
                        ...sl.tighter!,
                        stop_points: numOr(e.target.value, sl.tighter?.stop_points ?? 5),
                      },
                    })}
                  className={`w-14 ${NUM_FIELD_CLS}`}
                />
              </PathTip>
              <span className='text-sm text-muted-foreground'>pts at</span>
              <PathTip path={`${pathPrefix}.stop_loss.tighter.trigger_points`}>
                <input
                  type='number'
                  min='1'
                  value={sl.tighter?.trigger_points ?? 15}
                  onChange={(e) =>
                    patchSL({
                      tighter: {
                        ...sl.tighter!,
                        trigger_points: Math.max(
                          1,
                          numOr(e.target.value, sl.tighter?.trigger_points ?? 15),
                        ),
                      },
                    })}
                  className={`w-14 ${NUM_FIELD_CLS}`}
                />
              </PathTip>
              <span className='text-sm text-muted-foreground'>pts profit</span>
              <span className='text-xs text-muted-foreground/60'>· stop: + profit / − loss</span>
            </>
          )
          : (
            <Label
              path={`${pathPrefix}.stop_loss.tighter`}
              className='text-sm text-muted-foreground/50'
            >
              Tighten stop loss after reaching profit threshold
            </Label>
          )}
      </div>

      {!showTakeProfit && (
        <div className='text-xs text-muted-foreground/70'>
          Rides to the 8/21-EMA cross or EOD; the wide stop is the catastrophe backstop, not a
          profit cap.
        </div>
      )}

      {showTakeProfit && (
        <>
          {/* Move stop on first TP (→ BE) */}
          <div className='flex items-center gap-2'>
            <input
              type='checkbox'
              checked={sl?.stop_on_tp_points != null}
              onChange={(e) =>
                patchSL({
                  stop_on_tp_points: e.target.checked ? (sl?.stop_on_tp_points ?? 0) : null,
                })}
              className='h-4 w-4'
            />
            {sl?.stop_on_tp_points != null
              ? (
                <>
                  <Label path={`${pathPrefix}.stop_loss.stop_on_tp_points`}>Move stop to</Label>
                  <input
                    type='number'
                    title='+ = stop in profit · 0 = breakeven · − = stop in loss'
                    value={sl.stop_on_tp_points ?? 0}
                    onChange={(e) =>
                      patchSL({
                        stop_on_tp_points: numOr(e.target.value, sl.stop_on_tp_points ?? 0),
                      })}
                    className={`w-14 ${NUM_FIELD_CLS}`}
                  />
                  <span className='text-sm text-muted-foreground'>pts at TP1</span>
                  <span className='text-xs text-muted-foreground/60'>· + profit / − loss</span>
                </>
              )
              : (
                <Label
                  path={`${pathPrefix}.stop_loss.stop_on_tp_points`}
                  className='text-sm text-muted-foreground/50'
                >
                  Move stop when first take profit target is hit
                </Label>
              )}
          </div>

          {/* Take Profit — always present (every IBKR bracket requires a TP). */}
          <div>
            <div className='flex items-center gap-3 mb-2'>
              <Label
                path={`${pathPrefix}.take_profit`}
                className='text-sm font-medium text-muted-foreground'
              >
                Take Profit
              </Label>
            </div>

            <div className='ml-7 space-y-2'>
              {/* TP strategy: Key Level vs Fixed two-target (mutually exclusive). */}
              {(() => {
                const ftpOn = tp.fixed_twotp?.enabled === true
                const mode: 'key_level' | 'fixed_twotp' = ftpOn ? 'fixed_twotp' : 'key_level'
                return (
                  <div className='flex items-center gap-4 pb-1 border-b border-muted'>
                    <span className='text-sm font-medium text-muted-foreground'>
                      TP target source
                    </span>
                    <PathTip path={`${pathPrefix}.take_profit.key_level.enabled`}>
                      <label className='flex items-center gap-1.5 text-sm'>
                        <input
                          type='radio'
                          name={`tp-strategy-${pathPrefix}`}
                          checked={mode === 'key_level'}
                          onChange={() =>
                            patchTP({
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
                            })}
                          className='h-4 w-4'
                        />
                        Key Level
                      </label>
                    </PathTip>
                    <PathTip path={`${pathPrefix}.take_profit.fixed_twotp.enabled`}>
                      <label className='flex items-center gap-1.5 text-sm'>
                        <input
                          type='radio'
                          name={`tp-strategy-${pathPrefix}`}
                          checked={mode === 'fixed_twotp'}
                          onChange={() =>
                            patchTP({
                              key_level: tp.key_level
                                ? { ...tp.key_level, enabled: false }
                                : undefined,
                              remainder: tp.remainder
                                ? { ...tp.remainder, enabled: false }
                                : undefined,
                              fixed_twotp: tp.fixed_twotp
                                ? { ...tp.fixed_twotp, enabled: true }
                                : { ...defaultFixedTwoTp, enabled: true },
                            })}
                          className='h-4 w-4'
                        />
                        Fixed two-target
                      </label>
                    </PathTip>
                  </div>
                )
              })()}

              {/* Min level distance (Key Level only) */}
              {!tp.fixed_twotp?.enabled && (
                <div className='flex items-center gap-2'>
                  <Label path={`${pathPrefix}.take_profit.min_level_distance_points`}>
                    Consider levels at least
                  </Label>
                  <input
                    type='number'
                    min='1'
                    value={tp.min_level_distance_points ?? 20}
                    onChange={(e) =>
                      patchTP({
                        min_level_distance_points: Math.max(1, numOr(e.target.value, 20)),
                      })}
                    className={`w-16 ${NUM_FIELD_CLS}`}
                  />
                  <span className='text-sm text-muted-foreground'>pts away</span>
                </div>
              )}

              {/* Key Level settings */}
              {tp.key_level?.enabled && (
                <div className='space-y-2'>
                  <div className='flex items-center gap-2'>
                    <Label path={`${pathPrefix}.take_profit.key_level.max_targets`}>
                      <span className='text-sm text-muted-foreground'>Targets:</span>
                    </Label>
                    <input
                      type='number'
                      min='1'
                      max='2'
                      value={tp.key_level.max_targets ?? 1}
                      onChange={(e) => {
                        const n = Math.max(1, Math.min(2, parseInt(e.target.value) || 1))
                        const oldDist = tp.key_level?.distribution ?? [100]
                        let newDist = n === 1 ? [100] : [70, 30]
                        if (oldDist.length === n) newDist = oldDist
                        patchTP({
                          key_level: { ...tp.key_level!, max_targets: n, distribution: newDist },
                        })
                      }}
                      className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                    />
                    {(tp.key_level.max_targets ?? 1) >= 2
                      ? (
                        <>
                          <span className='text-sm text-muted-foreground'>Distribution:</span>
                          <button
                            type='button'
                            onClick={() => {
                              const dist = tp.key_level?.distribution ?? [30, 70]
                              const newFirst = Math.max(5, dist[0] - 5)
                              patchTP({
                                key_level: {
                                  ...tp.key_level!,
                                  distribution: [newFirst, 100 - newFirst],
                                },
                              })
                            }}
                            disabled={(tp.key_level.distribution?.[0] ?? 30) <= 5}
                            className='px-1.5 py-0.5 border rounded bg-background text-sm disabled:opacity-30'
                          >
                            −
                          </button>
                          <PathTip path={`${pathPrefix}.take_profit.key_level.distribution`}>
                            <span className='text-sm font-mono min-w-[4rem] text-center'>
                              {(tp.key_level.distribution ?? [30, 70]).join('/')}%
                            </span>
                          </PathTip>
                          <button
                            type='button'
                            onClick={() => {
                              const dist = tp.key_level?.distribution ?? [30, 70]
                              const newFirst = Math.min(95, dist[0] + 5)
                              patchTP({
                                key_level: {
                                  ...tp.key_level!,
                                  distribution: [newFirst, 100 - newFirst],
                                },
                              })
                            }}
                            disabled={(tp.key_level.distribution?.[0] ?? 30) >= 95}
                            className='px-1.5 py-0.5 border rounded bg-background text-sm disabled:opacity-30'
                          >
                            +
                          </button>
                        </>
                      )
                      : <span className='text-sm text-muted-foreground'>Distribution: 100%</span>}
                  </div>
                  <div className='flex items-center gap-2'>
                    <Label path={`${pathPrefix}.take_profit.key_level.min_target_spacing`}>
                      <span className='text-sm text-muted-foreground'>Min spacing:</span>
                    </Label>
                    <input
                      type='number'
                      min='5'
                      value={tp.key_level.min_target_spacing ?? 15}
                      onChange={(e) =>
                        patchTP({
                          key_level: {
                            ...tp.key_level!,
                            min_target_spacing: Math.max(5, numOr(e.target.value, 15)),
                          },
                        })}
                      className={`w-16 ${NUM_FIELD_CLS}`}
                    />
                    <span className='text-sm text-muted-foreground'>pts between targets</span>
                  </div>
                </div>
              )}

              {/* Fallback TP (Key Level only) */}
              {!tp.fixed_twotp?.enabled && (
                <div className='mt-2 flex items-center gap-2'>
                  <Label
                    path={`${pathPrefix}.take_profit.fallback_pts`}
                    className='text-sm text-muted-foreground'
                  >
                    TP1 fallback if no key levels within:
                  </Label>
                  <input
                    type='number'
                    value={tp.fallback_pts ?? ''}
                    onChange={(e) =>
                      patchTP({ fallback_pts: e.target.value ? parseFloat(e.target.value) : null })}
                    placeholder='off'
                    className={`w-20 ${NUM_FIELD_CLS}`}
                    min='0'
                  />
                  <span className='text-sm text-muted-foreground'>
                    pts (TP2 auto-sets to 1.4x based on backtesting)
                  </span>
                </div>
              )}

              {/* Fixed two-target TP */}
              {tp.fixed_twotp?.enabled && (() => {
                const ftp = tp.fixed_twotp!
                const qtySum = ftp.tp1_qty + ftp.tp2_qty
                const qtyMismatch = positionQty > 0 && qtySum !== positionQty
                const update = (patch: Partial<typeof ftp>) =>
                  patchTP({ fixed_twotp: { ...ftp, ...patch } })
                return (
                  <div className='space-y-2'>
                    <div className='flex items-center gap-2'>
                      <Label path={`${pathPrefix}.take_profit.fixed_twotp.tp1_pts`}>
                        <span className='text-sm text-muted-foreground'>TP1:</span>
                      </Label>
                      <input
                        type='number'
                        min='1'
                        value={ftp.tp1_pts}
                        onChange={(e) =>
                          update({ tp1_pts: Math.max(1, numOr(e.target.value, 60)) })}
                        className={`w-16 ${NUM_FIELD_CLS}`}
                      />
                      <span className='text-sm text-muted-foreground'>pts ×</span>
                      <PathTip path={`${pathPrefix}.take_profit.fixed_twotp.tp1_qty`}>
                        <input
                          type='number'
                          min='1'
                          step='1'
                          value={ftp.tp1_qty}
                          onChange={(e) =>
                            update({ tp1_qty: Math.max(1, parseInt(e.target.value) || 1) })}
                          className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                        />
                      </PathTip>
                      <span className='text-sm text-muted-foreground'>contracts</span>
                    </div>
                    <div className='flex items-center gap-2'>
                      <Label path={`${pathPrefix}.take_profit.fixed_twotp.tp2_pts`}>
                        <span className='text-sm text-muted-foreground'>TP2:</span>
                      </Label>
                      <input
                        type='number'
                        min='1'
                        value={ftp.tp2_pts}
                        onChange={(e) =>
                          update({ tp2_pts: Math.max(1, numOr(e.target.value, 100)) })}
                        className={`w-16 ${NUM_FIELD_CLS}`}
                      />
                      <span className='text-sm text-muted-foreground'>pts ×</span>
                      <PathTip path={`${pathPrefix}.take_profit.fixed_twotp.tp2_qty`}>
                        <input
                          type='number'
                          min='1'
                          step='1'
                          value={ftp.tp2_qty}
                          onChange={(e) =>
                            update({ tp2_qty: Math.max(1, parseInt(e.target.value) || 1) })}
                          className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                        />
                      </PathTip>
                      <span className='text-sm text-muted-foreground'>contracts</span>
                    </div>
                    {qtyMismatch && (
                      <div className='text-xs text-amber-600 dark:text-amber-400'>
                        TP1 qty + TP2 qty = {qtySum} but position quantity is {positionQty}.
                        {qtySum < positionQty
                          && " Remaining contracts won't have a take-profit target."}
                        {qtySum > positionQty
                          && ' Targets exceed position size — extras will be ignored.'}
                      </div>
                    )}
                    <div className='text-xs text-muted-foreground'>
                      Bypasses key-level scanning. SL falls back to <code>stop_loss.initial</code>.
                    </div>
                  </div>
                )
              })()}
            </div>
          </div>
        </>
      )}

      {showEmaCross && (() => {
        const ec = value.ema_cross ?? defaults.ema_cross!
        const patchEC = (patch: Partial<typeof ec>) =>
          onChange({ ...value, ema_cross: { ...ec, ...patch } })
        return (
          <div className='space-y-2'>
            <div className='flex items-center gap-2'>
              <input
                type='checkbox'
                checked={ec.enabled}
                onChange={(e) => patchEC({ enabled: e.target.checked })}
                className='h-4 w-4'
              />
              <Label
                path={`${pathPrefix}.ema_cross.enabled`}
                className='text-sm font-medium text-muted-foreground'
              >
                8/21-EMA Cross Exit
              </Label>
            </div>
            {ec.enabled && (
              <div className='ml-7 flex items-center gap-2 flex-wrap'>
                <span className='text-sm text-muted-foreground'>Close when the</span>
                <PathTip path={`${pathPrefix}.ema_cross.ema_fast`}>
                  <input
                    type='number'
                    min='1'
                    value={ec.ema_fast}
                    onChange={(e) =>
                      patchEC({ ema_fast: Math.max(1, parseInt(e.target.value) || 8) })}
                    className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                  />
                </PathTip>
                <span className='text-sm text-muted-foreground'>EMA crosses the</span>
                <PathTip path={`${pathPrefix}.ema_cross.ema_slow`}>
                  <input
                    type='number'
                    min='2'
                    value={ec.ema_slow}
                    onChange={(e) =>
                      patchEC({ ema_slow: Math.max(2, parseInt(e.target.value) || 21) })}
                    className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                  />
                </PathTip>
                <span className='text-sm text-muted-foreground'>EMA against the trade by</span>
                <PathTip path={`${pathPrefix}.ema_cross.min_separation_pts`}>
                  <input
                    type='number'
                    min='0'
                    value={ec.min_separation_pts}
                    onChange={(e) =>
                      patchEC({ min_separation_pts: Math.max(0, numOr(e.target.value, 20)) })}
                    className={`w-16 ${NUM_FIELD_CLS}`}
                  />
                </PathTip>
                <span className='text-sm text-muted-foreground'>pts on the</span>
                <PathTip path={`${pathPrefix}.ema_cross.timeframe`}>
                  <input
                    type='text'
                    value={ec.timeframe}
                    onChange={(e) => patchEC({ timeframe: e.target.value })}
                    className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                  />
                </PathTip>
                <span className='text-sm text-muted-foreground'>timeframe</span>
              </div>
            )}
          </div>
        )
      })()}

      {/* Stale-Trade BE */}
      <div className='space-y-2'>
        <div className='flex items-center gap-2'>
          <input
            type='checkbox'
            checked={stale?.enabled ?? false}
            onChange={(e) => e.target.checked
              ? patchStale({ enabled: true })
              : setStale(stale ? { ...stale, enabled: false } : null)}
            className='h-4 w-4'
          />
          <Label
            path={`${pathPrefix}.time_based.stale_trade_be`}
            className='text-sm font-medium text-muted-foreground'
          >
            Stale-Trade Break-Even
          </Label>
        </div>
        {stale?.enabled && (
          <div className='ml-7 flex items-center gap-2 flex-wrap'>
            <span className='text-sm text-muted-foreground'>If not</span>
            <PathTip path={`${pathPrefix}.time_based.stale_trade_be.min_profit_points`}>
              <input
                type='number'
                min='1'
                value={stale.min_profit_points ?? 35}
                onChange={(e) =>
                  patchStale({ min_profit_points: Math.max(1, numOr(e.target.value, 35)) })}
                className={`w-16 ${NUM_FIELD_CLS}`}
              />
            </PathTip>
            <span className='text-sm text-muted-foreground'>pts within</span>
            <PathTip path={`${pathPrefix}.time_based.stale_trade_be.minutes`}>
              <input
                type='number'
                min='5'
                step='5'
                value={stale.minutes ?? 60}
                onChange={(e) =>
                  patchStale({ minutes: Math.max(5, parseFloat(e.target.value) || 60) })}
                className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
              />
            </PathTip>
            <span className='text-sm text-muted-foreground'>min, move stop → BE during</span>
            <PathTip path={`${pathPrefix}.time_based.stale_trade_be.session`}>
              <select
                value={stale.session ?? 'on'}
                onChange={(e) =>
                  patchStale({ session: e.target.value as StaleTradeBESettings['session'] })}
                className='px-2 py-1.5 border rounded bg-background text-sm'
              >
                <option value='on'>ON only</option>
                <option value='rth'>RTH only</option>
                <option value='both'>both</option>
              </select>
            </PathTip>
          </div>
        )}
      </div>
    </div>
  )
}

function WindowsEditor(
  { windows, onChange, pathPrefix }: {
    windows: TimeWindow[]
    onChange: (next: TimeWindow[]) => void
    pathPrefix: string
  },
) {
  const update = (idx: number, patch: Partial<TimeWindow>) => {
    const next = windows.map((w, i) => (i === idx ? { ...w, ...patch } : w))
    onChange(next)
  }
  const remove = (idx: number) => onChange(windows.filter((_, i) => i !== idx))
  const add = () => onChange([...windows, { enabled: true, start: '07:30', end: '13:00' }])

  return (
    <div className='space-y-2'>
      <div className='flex items-center gap-2 text-xs text-muted-foreground'>
        <PathTip path={pathPrefix}>
          <span>Allowed windows (PT). Start &gt; End wraps past midnight. Empty = all hours.</span>
        </PathTip>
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
                Alerts firing outside any enabled window are skipped (badge: "Outside Allowed
                Window"). Bounds are inclusive HH:MM. If Start &gt; End the window wraps past
                midnight (e.g. 06:30 → 04:59 blocks only 05:00-06:29 PT).
              </p>
            </TooltipContent>
          </Tooltip>
        </TooltipProvider>
      </div>
      {windows.map((w, idx) => (
        <div key={idx} className='flex items-center gap-2 flex-wrap'>
          <PathTip path={`${pathPrefix}.${idx}.enabled`}>
            <input
              type='checkbox'
              checked={w.enabled ?? true}
              onChange={(e) => update(idx, { enabled: e.target.checked })}
              className='h-4 w-4'
              title={w.enabled === false ? 'Disabled (persists but ignored)' : 'Enabled'}
            />
          </PathTip>
          <PathTip path={`${pathPrefix}.${idx}.start`}>
            <input
              type='time'
              value={w.start}
              onChange={(e) => update(idx, { start: e.target.value })}
              className='w-24 px-1 py-1 border rounded-md bg-background text-sm'
            />
          </PathTip>
          <span className='text-xs text-muted-foreground'>to</span>
          <PathTip path={`${pathPrefix}.${idx}.end`}>
            <input
              type='time'
              value={w.end}
              onChange={(e) => update(idx, { end: e.target.value })}
              className='w-24 px-1 py-1 border rounded-md bg-background text-sm'
            />
          </PathTip>
          <PathTip path={`${pathPrefix}.${idx}.label`}>
            <input
              type='text'
              value={w.label ?? ''}
              placeholder='label (optional)'
              onChange={(e) => update(idx, { label: e.target.value || undefined })}
              className='flex-1 min-w-[120px] px-2 py-1 border rounded-md bg-background text-xs'
            />
          </PathTip>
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
  return <PathTip path={path}>{label}</PathTip>
}

// Wraps any control (input/select/radio/span) in the copy-the-json-field hovertip.
// Use directly on value inputs that don't have an adjacent path-bearing <Label>,
// so every setting exposes its JSON path.
function PathTip({ path, children }: { path: string; children: React.ReactNode }) {
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>{children}</TooltipTrigger>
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
