import React, { useState, useEffect, useCallback, useMemo } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Settings, PlayCircle, Database, ArrowRight, RefreshCw, FileJson, BarChart3, AlertTriangle } from 'lucide-react'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { api } from '@/api/client'
import { useSystemStore } from '@/stores/useSystemStore'
import type { TradingProfile, DataAvailabilityResponse, BacktestRun } from '@/api/types'

// Date helpers
const getTwoYearsAgo = () => {
  const d = new Date()
  d.setFullYear(d.getFullYear() - 2)
  const year = d.getFullYear()
  const month = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

const getToday = () => {
  const now = new Date()
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function formatExitReason(reason: string): string {
  const labels: Record<string, string> = {
    target: 'Take Profit',
    stop_loss: 'Stop Loss',
    breakeven: 'Breakeven Stop',
    trailing_stop: 'Trailing Stop',
    ema_exit: 'EMA Exit',
    eod_close: 'EOD Close',
    manual: 'Manual',
  }
  return labels[reason] || reason.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase())
}

function getExitReasonColor(reason: string): string {
  const colors: Record<string, string> = {
    target: 'border-green-500 text-green-500',
    stop_loss: 'border-red-500 text-red-500',
    breakeven: 'border-blue-500 text-blue-500',
    trailing_stop: 'border-yellow-500 text-yellow-500',
    ema_exit: 'border-orange-500 text-orange-500',
    eod_close: 'border-gray-500 text-gray-500',
  }
  return colors[reason] || 'border-muted-foreground text-muted-foreground'
}

interface BacktestResult {
  run_id?: string
  date?: string
  date_range?: { start: string; end: string; days: number }
  params: any
  alerts_processed: number
  alerts_by_source?: Record<string, number>
  alerts_skipped: number
  total_trades: number
  wins: number
  losses: number
  win_rate: number
  total_pnl_dollars: number
  total_points: number
  avg_win_dollars: number
  avg_loss_dollars: number
  profit_factor: number
  max_drawdown_pct: number
  tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
  time_of_day_analysis?: Record<string, { count: number; wins: number; win_rate: number; total_pnl: number; avg_pnl: number }>
  daily_results?: Array<{
    date: string
    trades: number
    wins: number
    losses: number
    pnl_dollars: number
    points?: number
    alerts_processed?: number
    win_rate?: number
    tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
    exit_breakdown?: Record<string, number>
    breakeven_count?: number
  }>
  trade_log?: string[]
  trades_detail?: any[]
  skipped_alerts?: any[]
  // Aggregate exit stats
  exit_breakdown?: Record<string, number>
  breakeven_count?: number
}

// localStorage keys
const BACKTEST_RUN_ID_KEY = 'backtest-run-id'
const BACKTEST_SELECTED_PROFILE_KEY = 'backtest-selected-profile'

// Legacy keys to clean up
const LEGACY_KEYS = [
  'keryx_backtest_run_id',
  'keryx_backtest_selected_profile_tab',
  'keryx_backtest_state',
]

export function Backtest() {
  const { setActiveTab, enterHistoricalMode } = useSystemStore()

  // Clean up legacy localStorage keys on mount
  useEffect(() => {
    LEGACY_KEYS.forEach(key => localStorage.removeItem(key))
  }, [])

  // Saved run ID for rehydration
  const [, setSavedRunId] = useState<string | null>(() => {
    return localStorage.getItem(BACKTEST_RUN_ID_KEY)
  })
  const [isRehydrating, setIsRehydrating] = useState(!!localStorage.getItem(BACKTEST_RUN_ID_KEY))

  // Date selection state - will be rehydrated from saved run or set to most recent trading day
  const [startDate, setStartDate] = useState<string>(getToday())
  const [endDate, setEndDate] = useState<string>(getToday())

  // UI state
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string>('')
  const abortControllerRef = React.useRef<AbortController | null>(null)
  // Track if user has manually changed dates (for future use)
  const [, setDatesChangedByUser] = useState(false)
  const [resultsTab, setResultsTab] = useState<'profile' | 'latest' | 'datacheck'>(() => {
    // Show Results tab if we have a saved run, otherwise data check
    return localStorage.getItem(BACKTEST_RUN_ID_KEY) ? 'latest' : 'datacheck'
  })

  // Profile snapshot state (fetched on-demand)
  const [configSnapshot, setConfigSnapshot] = useState<Record<string, unknown> | null>(null)
  const [configSnapshotLoading, setConfigSnapshotLoading] = useState(false)

  // Results state - will be rehydrated from saved run
  const [result, setResult] = useState<BacktestResult | null>(null)

  // Day selection for multi-day results
  const [selectedDay, setSelectedDay] = useState<string>('all')

  // Computed stats based on day selection
  const displayedStats = useMemo(() => {
    if (!result) return null

    if (selectedDay === 'all' || !result.daily_results) {
      return {
        alerts: result.alerts_processed,
        trades: result.total_trades,
        wins: result.wins,
        losses: result.losses,
        winRate: result.win_rate,
        points: result.total_points,
        pnl: result.total_pnl_dollars,
        tagAnalysis: result.tag_analysis || {},
        exitBreakdown: result.exit_breakdown || {},
        breakevenCount: result.breakeven_count || 0,
      }
    }

    const dayResult = result.daily_results.find(d => d.date === selectedDay)
    if (!dayResult) return null

    return {
      alerts: dayResult.alerts_processed || 0,
      trades: dayResult.trades,
      wins: dayResult.wins,
      losses: dayResult.losses,
      winRate: dayResult.win_rate || (dayResult.trades > 0 ? Math.round(100 * dayResult.wins / dayResult.trades) : 0),
      points: dayResult.points || 0,
      pnl: dayResult.pnl_dollars,
      tagAnalysis: dayResult.tag_analysis || {},
      exitBreakdown: dayResult.exit_breakdown || {},
      breakevenCount: dayResult.breakeven_count || 0,
    }
  }, [result, selectedDay])

  // Profile selection (single profile)
  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const [selectedProfile, setSelectedProfile] = useState<string>(() => {
    return localStorage.getItem(BACKTEST_SELECTED_PROFILE_KEY) || ''
  })

  // Data availability check state
  const [availabilityResult, setAvailabilityResult] = useState<DataAvailabilityResponse | null>(null)
  const [availabilityLoading, setAvailabilityLoading] = useState(false)

  // Load profiles and return the selected profile's ticker
  const loadProfiles = useCallback(async (): Promise<{ profiles: TradingProfile[]; selectedTicker: string }> => {
    try {
      const data = await api.getTradingProfiles()
      setProfiles(data.profiles)

      let selectedProfile: TradingProfile | undefined

      // Auto-select BACKTEST profile if available, otherwise DEFAULT
      let autoSelectedProfile: TradingProfile | undefined
      if (data.profiles.length > 0) {
        const backtestProfile = data.profiles.find(p => p.name === 'BACKTEST')
        const defaultProfile = data.profiles.find(p => p.name === 'DEFAULT')
        if (backtestProfile) {
          autoSelectedProfile = backtestProfile
          setSelectedProfile(backtestProfile.name)
        } else if (defaultProfile) {
          autoSelectedProfile = defaultProfile
          setSelectedProfile(defaultProfile.name)
        } else {
          autoSelectedProfile = data.profiles[0]
          setSelectedProfile(data.profiles[0].name)
        }
      }

      // Get ticker from selected profile (default to SPY)
      const ticker = autoSelectedProfile?.settings?.position?.ticker || 'SPY'
      return { profiles: data.profiles, selectedTicker: ticker }
    } catch (error) {
      console.error('Failed to load profiles:', error)
      return { profiles: [], selectedTicker: 'SPY' }
    }
  }, [])

  // Find the most recent trading day by checking market status
  const getMostRecentTradingDay = useCallback(async (ticker: string): Promise<string> => {
    const today = new Date()
    const checkDate = new Date(today)

    // Try up to 10 days back to find a trading day
    for (let i = 0; i < 10; i++) {
      const dateStr = checkDate.toISOString().split('T')[0]
      try {
        const status = await api.isDateTradingDay(dateStr, ticker)
        if (status.is_trading_day) {
          return dateStr
        }
      } catch (err) {
        console.error(`Failed to check market status for ${dateStr}:`, err)
      }
      // Go back one day
      checkDate.setDate(checkDate.getDate() - 1)
    }

    // Fallback to today if we can't determine
    return getToday()
  }, [])

  // Initialize page on mount - rehydrate from saved run or set defaults
  useEffect(() => {
    const initialize = async () => {
      const runId = localStorage.getItem(BACKTEST_RUN_ID_KEY)

      if (runId) {
        // REHYDRATION PATH: Just fetch saved run + profiles for dropdown
        // No auto-selection, no trading day checks - all state comes from saved run
        try {
          // Fetch profiles (for dropdown) and saved run in parallel
          const [profilesData, run] = await Promise.all([
            api.getTradingProfiles(),
            api.getBacktestRun(runId)
          ])

          // Populate profile dropdown (but don't auto-select)
          setProfiles(profilesData.profiles)

          if (run) {
            // Populate all UI state from saved run
            setStartDate(run.date_range_start)
            setEndDate(run.date_range_end)

            if (run.results) {
              // Reconstruct date_range from run metadata if this is a multi-day run
              const results = run.results as unknown as BacktestResult
              if (run.date_range_start !== run.date_range_end && results.daily_results?.length) {
                results.date_range = {
                  start: run.date_range_start,
                  end: run.date_range_end,
                  days: results.daily_results.length
                }
              }
              setResult(results)
            }

            // Check if stored DA is in new format (has ✓/✗ in trade_alerts details)
            const da = run.data_availability as DataAvailabilityResponse | null
            const hasNewFormat = da?.requirements?.some(r =>
              r.data_type === 'trade_alerts' &&
              (r.details?.includes('✓') || r.details?.includes('✗'))
            )

            if (da && hasNewFormat) {
              // New format - use it directly
              setAvailabilityResult(da)
              setLastCheckedStartDate(run.date_range_start)
              setLastCheckedEndDate(run.date_range_end)
            }
            // If old format or no DA, leave availabilityResult null
            // The user can click refresh to get new format

            if (run.profile_name) {
              setSelectedProfile(run.profile_name)
            }

            setResultsTab('latest')
            setIsRehydrating(false)
            return
          }
        } catch (err) {
          console.error('Failed to rehydrate from saved run:', err)
          localStorage.removeItem(BACKTEST_RUN_ID_KEY)
          setSavedRunId(null)
        }
      }

      // FRESH START PATH: Load profiles with auto-selection, find most recent trading day
      const { selectedTicker } = await loadProfiles()
      const recentTradingDay = await getMostRecentTradingDay(selectedTicker)
      setStartDate(recentTradingDay)
      setEndDate(recentTradingDay)
      setIsRehydrating(false)
    }

    initialize()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Persist selected profile to localStorage
  useEffect(() => {
    if (selectedProfile) {
      localStorage.setItem(BACKTEST_SELECTED_PROFILE_KEY, selectedProfile)
    }
  }, [selectedProfile])

  // Fetch config snapshot when profile tab is active
  // This ensures we always show the latest run's config from localStorage
  useEffect(() => {
    if (resultsTab !== 'profile') return

    const runId = localStorage.getItem(BACKTEST_RUN_ID_KEY)
    if (!runId) {
      setConfigSnapshot(null)
      return
    }

    const fetchConfigSnapshot = async () => {
      setConfigSnapshotLoading(true)
      try {
        const run = await api.getBacktestRun(runId)
        setConfigSnapshot(run.config_snapshot)
      } catch (err) {
        console.error('Failed to fetch config snapshot:', err)
        setConfigSnapshot(null)
      } finally {
        setConfigSnapshotLoading(false)
      }
    }

    fetchConfigSnapshot()
  }, [resultsTab])

  // Track the last checked date range
  const [lastCheckedStartDate, setLastCheckedStartDate] = useState<string | null>(null)
  const [lastCheckedEndDate, setLastCheckedEndDate] = useState<string | null>(null)

  const runAvailabilityCheck = async () => {
    // Switch to data check tab
    setResultsTab('datacheck')

    if (!startDate || !endDate) return
    if (!selectedProfile) return

    setAvailabilityLoading(true)
    setAvailabilityResult(null)

    try {
      // Use the new profile-aware check-availability endpoint
      const result = await api.checkAvailability(selectedProfile, startDate, endDate)
      setAvailabilityResult(result)
      setLastCheckedStartDate(startDate)
      setLastCheckedEndDate(endDate)
    } catch (err) {
      console.error('Availability check failed:', err)
    } finally {
      setAvailabilityLoading(false)
    }
  }

  // Check if the Set button should be enabled (dates changed from last check)
  const isSetButtonEnabled = (startDate !== lastCheckedStartDate || endDate !== lastCheckedEndDate) && !availabilityLoading

  const runBacktest = async () => {
    if (!startDate || !endDate) {
      setError('Please select start and end dates')
      return
    }

    if (!selectedProfile) {
      setError('Please select a profile')
      return
    }

    setLoading(true)
    setError('')
    setResult(null)
    setResultsTab('latest')
    // Clear previous run ID - will be replaced when new run completes
    localStorage.removeItem(BACKTEST_RUN_ID_KEY)
    setSavedRunId(null)

    // Create AbortController for this run
    const controller = new AbortController()
    abortControllerRef.current = controller

    // Determine if this is a single-day or date-range backtest
    const isSingleDay = startDate === endDate

    try {
      const requestBody: any = {
        profile_name: selectedProfile,
      }

      // Add date or date_range based on whether start == end
      if (isSingleDay) {
        requestBody.date = startDate
      } else {
        requestBody.date_range = { start: startDate, end: endDate }
      }

      const response = await fetch('/api/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody),
        signal: controller.signal
      })

      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`)
      }

      const data = await response.json()

      if (data.error) {
        setError(data.error)
      } else {
        setResult(data)
        // Store run_id for rehydration
        if (data.run_id) {
          localStorage.setItem(BACKTEST_RUN_ID_KEY, data.run_id)
          setSavedRunId(data.run_id)
        }
        // Get first day's P&L from daily_results, or total if single day
        const firstDayPnL = data.daily_results?.[0]?.pnl_dollars ?? data.total_pnl_dollars
        // Enter historical mode with first day of range and first day's P&L
        enterHistoricalMode(startDate, selectedProfile, firstDayPnL)
      }

    } catch (err: any) {
      // Don't show error for user-initiated abort
      if (err.name === 'AbortError') {
        console.log('Backtest stopped by user')
        return
      }
      console.error('Backtest failed:', err)
      setError(err.message || 'Backtest failed')
    } finally {
      setLoading(false)
      abortControllerRef.current = null
    }
  }

  const stopBacktest = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
      abortControllerRef.current = null
      setLoading(false)
    }
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-3xl font-bold">Backtester</h2>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Left Panel - Input */}
        <div className="lg:col-span-1">
          <Card className="relative">
            {/* Rehydration Overlay */}
            {isRehydrating && (
              <div className="absolute inset-0 bg-background/80 backdrop-blur-sm z-10 flex items-center justify-center rounded-lg">
                <div className="text-center">
                  <div className="animate-spin w-8 h-8 border-2 border-blue-500 border-t-transparent rounded-full mx-auto mb-3"></div>
                  <div className="text-sm font-medium">Restoring previous backtest...</div>
                  <div className="text-xs text-muted-foreground mt-1">Loading saved run data</div>
                </div>
              </div>
            )}
            <CardHeader>
              <CardTitle>Configuration</CardTitle>
            </CardHeader>
            <CardContent className="space-y-6">
              {/* ===== TRADE ALERT DATE(S) ===== */}
              <div className="relative pb-6 border-b border-border">
                <div className="mb-3">
                  <h3 className="text-sm font-semibold">Trade Alert Date(s)</h3>
                  <p className="text-xs text-muted-foreground">Set same date for single-day, or different dates for a range</p>
                </div>

                <div className="space-y-3">
                  {/* Date Pickers - always show both */}
                  <div className="space-y-2">
                    <div>
                      <label className="text-xs text-muted-foreground mb-1 block">Start Date</label>
                      <input
                        type="date"
                        value={startDate}
                        onChange={(e) => {
                          const newStart = e.target.value
                          setStartDate(newStart)
                          // Auto-adjust end date if start > end
                          if (endDate && newStart > endDate) {
                            setEndDate(newStart)
                          }
                          setDatesChangedByUser(true)
                        }}
                        min={getTwoYearsAgo()}
                        max={getToday()}
                        disabled={loading || isRehydrating}
                        className="w-full p-2 border rounded bg-background text-sm"
                        style={{ colorScheme: 'dark' }}
                      />
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground mb-1 block">End Date</label>
                      <input
                        type="date"
                        value={endDate}
                        onChange={(e) => {
                          const newEnd = e.target.value
                          setEndDate(newEnd)
                          // Auto-adjust start date if end < start
                          if (startDate && newEnd < startDate) {
                            setStartDate(newEnd)
                          }
                          setDatesChangedByUser(true)
                        }}
                        min={getTwoYearsAgo()}
                        max={getToday()}
                        disabled={loading || isRehydrating}
                        className="w-full p-2 border rounded bg-background text-sm"
                        style={{ colorScheme: 'dark' }}
                      />
                    </div>
                    {/* Days selected + Set button row */}
                    <div className="flex items-center justify-between mt-3">
                      <div className="text-xs text-muted-foreground">
                        {startDate && endDate && startDate !== endDate
                          ? `${Math.ceil((new Date(endDate).getTime() - new Date(startDate).getTime()) / (1000 * 60 * 60 * 24)) + 1} days selected`
                          : '\u00A0'}
                      </div>
                      <Button
                        onClick={() => runAvailabilityCheck()}
                        disabled={!isSetButtonEnabled || loading || !startDate || !endDate}
                        size="sm"
                        className={`px-3 ${
                          isSetButtonEnabled
                            ? 'bg-yellow-600 hover:bg-yellow-700 text-white'
                            : 'bg-blue-600 hover:bg-blue-700 text-white'
                        }`}
                      >
                        Set
                      </Button>
                    </div>
                  </div>
                </div>
              </div>

              {/* ===== TRADING PROFILE ===== */}
              <div className="relative pb-6">
                <div className="mb-3 flex items-center justify-between">
                  <h3 className="text-sm font-semibold">Trading Profile</h3>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setActiveTab('profiles')}
                    className="flex items-center gap-1 h-7 text-xs"
                  >
                    <Settings className="w-3 h-3" />
                    Manage
                  </Button>
                </div>

                <div className="space-y-2">
                  {profiles.map((profile) => (
                    <div key={profile.name} className="flex items-center gap-2">
                      <input
                        type="radio"
                        name="profile"
                        id={`profile-${profile.name}`}
                        checked={selectedProfile === profile.name}
                        onChange={() => setSelectedProfile(profile.name)}
                        disabled={loading || isRehydrating}
                        className="cursor-pointer disabled:cursor-not-allowed"
                      />
                      <label htmlFor={`profile-${profile.name}`} className="text-sm cursor-pointer flex-1">
                        {profile.name}
                      </label>
                    </div>
                  ))}

                  {profiles.length === 0 && (
                    <div className="text-sm text-muted-foreground py-4 text-center">
                      No profiles found. Create one on the Profiles tab.
                    </div>
                  )}
                </div>
              </div>

              {/* Run Button */}
              <Button
                onClick={runBacktest}
                disabled={loading || isRehydrating || !selectedProfile || !startDate || !endDate}
                className="w-full bg-green-600 hover:bg-green-700"
                size="lg"
              >
                {loading ? 'Running Backtest...' : (
                  <span className="flex items-center gap-2">
                    <PlayCircle className="w-5 h-5" />
                    Run Backtest
                  </span>
                )}
              </Button>

              {error && (
                <div className="p-3 bg-red-500/10 border border-red-500/30 rounded text-red-600 text-sm">
                  ❌ {error}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Right Panel - Results */}
        <div className="lg:col-span-2">
          {/* Results Tabs with Recheck button */}
          <div className="flex items-center justify-between mb-4">
            <Tabs>
              <TabsList>
                <TabsTrigger
                  active={resultsTab === 'profile'}
                  onClick={() => setResultsTab('profile')}
                >
                  <FileJson className="w-3.5 h-3.5 mr-1" />
                  Profile Snapshot
                </TabsTrigger>
                <TabsTrigger
                  active={resultsTab === 'datacheck'}
                  onClick={() => setResultsTab('datacheck')}
                >
                  <Database className="w-3.5 h-3.5 mr-1" />
                  Available Data
                </TabsTrigger>
                <TabsTrigger
                  active={resultsTab === 'latest'}
                  onClick={() => setResultsTab('latest')}
                >
                  <BarChart3 className="w-3.5 h-3.5 mr-1" />
                  Backtest Results
                </TabsTrigger>
              </TabsList>
            </Tabs>
            {resultsTab === 'datacheck' && (
              <Button
                onClick={() => runAvailabilityCheck()}
                disabled={availabilityLoading || !startDate || !endDate}
                className="bg-orange-500 hover:bg-orange-600 text-white cursor-pointer px-2 py-1 h-7 gap-[3px]"
                size="sm"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                <Database className="w-3.5 h-3.5" />
              </Button>
            )}
          </div>

          {/* Profile Snapshot Tab */}
          {resultsTab === 'profile' && (
            <Card>
              <CardContent className="pt-6">
                {configSnapshotLoading && (
                  <div className="flex items-center gap-2 text-muted-foreground">
                    <div className="animate-spin w-4 h-4 border-2 border-blue-500 border-t-transparent rounded-full" />
                    Loading...
                  </div>
                )}
                {!configSnapshotLoading && !configSnapshot && (
                  <div className="text-muted-foreground text-sm">
                    No backtest run found. Run a backtest to see the profile snapshot.
                  </div>
                )}
                {!configSnapshotLoading && configSnapshot && (
                  <pre className="bg-zinc-900 p-4 rounded-lg overflow-auto max-h-[1200px] text-xs font-mono border border-zinc-700">
                    {JSON.stringify(configSnapshot, null, 2).split('\n').map((line, i) => {
                      // Syntax highlight JSON
                      const highlighted = line
                        // Keys (before colon)
                        .replace(/^(\s*)("[\w_]+")(:\s*)/g, '$1<span class="text-purple-400">$2</span>$3')
                        // String values
                        .replace(/:\s*("(?:[^"\\]|\\.)*")([,\s]*$)/g, ': <span class="text-green-400">$1</span>$2')
                        // Numbers
                        .replace(/:\s*(-?\d+\.?\d*)([,\s]*$)/g, ': <span class="text-amber-400">$1</span>$2')
                        // Booleans
                        .replace(/:\s*(true|false)([,\s]*$)/g, ': <span class="text-blue-400">$1</span>$2')
                        // null
                        .replace(/:\s*(null)([,\s]*$)/g, ': <span class="text-red-400">$1</span>$2')
                        // Brackets
                        .replace(/([[{}\]])/g, '<span class="text-zinc-500">$1</span>')
                      return <span key={i} dangerouslySetInnerHTML={{ __html: highlighted + '\n' }} />
                    })}
                  </pre>
                )}
              </CardContent>
            </Card>
          )}

          {/* Results Tab */}
          {resultsTab === 'latest' && (
            <>
              {loading && (
                <Card>
                  <CardContent className="flex items-center justify-center h-64">
                    <div className="text-center">
                      <div className="text-lg font-semibold mb-2">Running backtest...</div>
                      <div className="text-sm text-muted-foreground mb-4">
                        Processing trade alerts and calculating results ⏳
                      </div>
                      <Button
                        variant="destructive"
                        onClick={stopBacktest}
                        className="mt-2"
                      >
                        Stop Backtest
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              )}

              {!loading && !result && (
                <Card>
                  <CardContent className="flex items-center justify-center h-64">
                    <div className="text-center text-muted-foreground">
                      <div className="text-lg mb-2">No results yet</div>
                      <div className="text-sm">Select dates and a profile, then run a backtest</div>
                    </div>
                  </CardContent>
                </Card>
              )}

              {/* Results */}
              {!loading && result && displayedStats && (
                <div className="space-y-4">
                  {/* Compact Summary Bar */}
                  <div className="p-4 rounded-lg border bg-card">
                    <div className="flex flex-wrap items-center gap-4 text-sm">
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">Alerts:</span>
                        <span className="font-medium">{displayedStats.alerts}</span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">Trades:</span>
                        <span className="font-medium">{displayedStats.trades}</span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">W-L:</span>
                        <span className="font-medium">{displayedStats.wins}-{displayedStats.losses}</span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">Win Rate:</span>
                        <span className={`font-medium ${displayedStats.winRate >= 70 ? 'text-green-500' : displayedStats.winRate >= 50 ? 'text-yellow-500' : 'text-red-500'}`}>
                          {displayedStats.winRate}%
                        </span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">Points:</span>
                        <span className={`font-bold ${displayedStats.points >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                          {displayedStats.points >= 0 ? '+' : ''}{displayedStats.points?.toFixed(1) || '0'}
                        </span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">P&L:</span>
                        <span className={`font-bold ${displayedStats.pnl >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                          {displayedStats.pnl >= 0 ? '+' : ''}${displayedStats.pnl.toFixed(0)}
                        </span>
                      </div>
                    </div>
                  </div>

                  {/* Exit Breakdown */}
                  {displayedStats.exitBreakdown && Object.keys(displayedStats.exitBreakdown).length > 0 && (
                    <div className="p-4 rounded-lg border bg-card">
                      <div className="flex items-center justify-between mb-2">
                        <h4 className="text-sm font-semibold">Exit Breakdown</h4>
                        {displayedStats.breakevenCount > 0 && (
                          <Badge variant="secondary" className="text-xs">
                            {displayedStats.breakevenCount} hit BE
                          </Badge>
                        )}
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {Object.entries(displayedStats.exitBreakdown)
                          .sort(([, a], [, b]) => b - a)
                          .map(([reason, count]) => (
                            <Badge key={reason} variant="outline" className={`text-xs ${getExitReasonColor(reason)}`}>
                              {formatExitReason(reason)}: {count}
                            </Badge>
                          ))}
                      </div>
                    </div>
                  )}

                  {/* Go to Dashboard Button */}
                  {result.date_range && result.daily_results && result.daily_results.length > 0 ? (
                    <div className="flex gap-2">
                      <select
                        value={selectedDay}
                        onChange={(e) => setSelectedDay(e.target.value)}
                        className="flex-1 bg-background border border-input rounded-md px-3 py-2 text-sm"
                      >
                        <option value="all">All Days ({result.daily_results.length} days)</option>
                        {result.daily_results.map((day) => (
                          <option key={day.date} value={day.date}>
                            {day.date} — {day.trades} trades, ${day.pnl_dollars >= 0 ? '+' : ''}{day.pnl_dollars}
                          </option>
                        ))}
                      </select>
                      <Button
                        onClick={() => {
                          // Use selectedDay if it's a specific day, otherwise use first day
                          const dateToUse = selectedDay !== 'all' ? selectedDay : result.daily_results?.[0]?.date || startDate
                          const dayResult = result.daily_results?.find(d => d.date === dateToUse)
                          enterHistoricalMode(dateToUse, selectedProfile, dayResult?.pnl_dollars)
                          setActiveTab('dashboard')
                        }}
                        className="bg-green-600 hover:bg-green-700"
                        size="lg"
                      >
                        <ArrowRight className="w-5 h-5 mr-2" />
                        Go to Dashboard
                      </Button>
                    </div>
                  ) : (
                    <Button
                      onClick={() => {
                        enterHistoricalMode(startDate, selectedProfile, result.total_pnl_dollars)
                        setActiveTab('dashboard')
                      }}
                      className="w-full bg-green-600 hover:bg-green-700"
                      size="lg"
                    >
                      <ArrowRight className="w-5 h-5 mr-2" />
                      Go to Dashboard
                    </Button>
                  )}

                  {/* Tag Analysis */}
                  {displayedStats.tagAnalysis && Object.keys(displayedStats.tagAnalysis).length > 0 && (
                    <Card>
                      <CardHeader>
                        <CardTitle>Tag Performance Analysis</CardTitle>
                      </CardHeader>
                      <CardContent>
                        <div className="space-y-2">
                          {Object.entries(displayedStats.tagAnalysis)
                            .sort(([, a], [, b]) => b.total_pnl - a.total_pnl)
                            .map(([tag, stats]) => {
                              const winRate = stats.count > 0 ? (stats.wins / stats.count) * 100 : 0

                              return (
                                <div
                                  key={tag}
                                  className="flex items-center justify-between p-3 rounded bg-muted/30 gap-3"
                                >
                                  <div className="flex-1">
                                    <Badge variant="secondary" className="text-sm font-normal">
                                      {tag}
                                    </Badge>
                                    <div className="text-xs text-muted-foreground mt-1">
                                      {stats.count} trades • {stats.wins}/{stats.count} wins ({winRate.toFixed(0)}%)
                                    </div>
                                  </div>
                                  <div className={`font-bold text-lg ${stats.total_pnl >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                                    {stats.total_pnl >= 0 ? '+' : ''}${stats.total_pnl.toFixed(0)}
                                  </div>
                                </div>
                              )
                            })}
                        </div>
                      </CardContent>
                    </Card>
                  )}
                </div>
              )}
            </>
          )}

          {/* Data Checks Tab */}
          {resultsTab === 'datacheck' && (
            <div className="space-y-4">
              {/* Loading indicator */}
              {availabilityLoading && (
                <div className="flex items-center gap-2 text-muted-foreground p-3 bg-muted/30 rounded">
                  <Database className="w-4 h-4 animate-pulse" />
                  <span>Checking data availability...</span>
                </div>
              )}

              {/* Empty state */}
              {!availabilityResult && !availabilityLoading && (
                <div className="flex items-center justify-center h-32 text-muted-foreground text-sm">
                  No availability check yet. Click Set or the refresh button to check.
                </div>
              )}

              {/* Availability Result */}
              {availabilityResult && (
                <div className="space-y-4">
                  {/* Summary Card */}
                  <div className={`p-4 rounded-lg border ${
                    availabilityResult.can_proceed
                      ? availabilityResult.has_gaps
                        ? 'border-yellow-500/50 bg-yellow-500/5'
                        : 'border-green-500/50 bg-green-500/5'
                      : 'border-red-500/50 bg-red-500/5'
                  }`}>
                    <div className="flex items-center justify-between mb-2">
                      <span className="font-semibold">
                        Data Availability Report for Profile "{availabilityResult.profile_name}"
                        {(() => {
                          const profile = profiles.find(p => p.name === availabilityResult.profile_name)
                          const ticker = profile?.settings?.position?.ticker
                          return ticker ? ` (${ticker})` : ''
                        })()}
                      </span>
                      <div className="text-right">
                        <div className="text-xs text-muted-foreground">
                          {availabilityResult.start_date} → {availabilityResult.end_date}
                        </div>
                        <div className="text-xs text-muted-foreground">
                          {(() => {
                            // Calculate trading days from price requirement's expected field
                            const priceReq = availabilityResult.requirements.find(r => r.data_type === 'prices')
                            const days = priceReq ? Math.ceil(priceReq.expected / 4680) : 1
                            return `${days} trading day${days !== 1 ? 's' : ''}`
                          })()}
                        </div>
                      </div>
                    </div>
                  </div>

                  {/* Requirements Table */}
                  <div className="rounded border">
                    <table className="w-full text-sm">
                      <thead className="bg-muted/50">
                        <tr>
                          <th className="text-left p-2">Requirement</th>
                          <th className="text-left p-2">Ticker</th>
                          <th className="text-left p-2">Coverage</th>
                          <th className="text-left p-2">Details</th>
                        </tr>
                      </thead>
                      <tbody>
                        {availabilityResult.requirements.map((req, idx) => {
                          // Format requirement name
                          const reqName = req.data_type === 'trade_alerts' ? 'Trade Alerts' :
                                         req.data_type === 'prices' ? 'Prices' :
                                         req.data_type.charAt(0).toUpperCase() + req.data_type.slice(1)

                          // Calculate coverage display for trade alerts
                          const getAlertCoverage = (count: number) => {
                            if (count > 7) return { label: 'Excellent', color: 'text-green-500' }
                            if (count >= 4) return { label: 'Good', color: 'text-blue-500' }
                            if (count >= 2) return { label: 'OK', color: 'text-yellow-500' }
                            return { label: 'Minimal', color: 'text-orange-500' }
                          }

                          // Check if ticker is a futures contract (MES, MNQ, ES, NQ, etc.)
                          const isFuturesTicker = (ticker: string) => {
                            const base = ticker.replace(/[0-9!]+$/, '').toUpperCase()
                            return ['MES', 'MNQ', 'ES', 'NQ', 'RTY', 'YM'].includes(base)
                          }

                          // Show warning for futures tickers with low price coverage
                          const showFuturesWarning = req.data_type === 'prices' &&
                            req.coverage_pct < 95 &&
                            isFuturesTicker(req.ticker)

                          return (
                            <tr key={idx} className="border-t">
                              <td className="p-2 font-medium">{reqName}</td>
                              <td className="p-2">{req.ticker}</td>
                              <td className="p-2">
                                {req.data_type === 'trade_alerts' ? (
                                  <span className={getAlertCoverage(req.available).color}>
                                    {getAlertCoverage(req.available).label}
                                  </span>
                                ) : (
                                  <span className="inline-flex items-center gap-1">
                                    <span className={
                                      req.coverage_pct >= 90 ? 'text-green-500' :
                                      req.coverage_pct >= 50 ? 'text-yellow-500' : 'text-red-500'
                                    }>
                                      {req.coverage_pct.toFixed(0)}%
                                    </span>
                                    {showFuturesWarning && (
                                      <TooltipProvider>
                                        <Tooltip>
                                          <TooltipTrigger asChild>
                                            <AlertTriangle className="w-4 h-4 text-yellow-500 cursor-help" />
                                          </TooltipTrigger>
                                          <TooltipContent className="bg-yellow-600 text-white border-yellow-600 max-w-xs">
                                            <p>Suggest switching to SPX as the position ticker because ThetaData cannot retrieve historical futures prices.</p>
                                          </TooltipContent>
                                        </Tooltip>
                                      </TooltipProvider>
                                    )}
                                  </span>
                                )}
                              </td>
                              <td className="p-2 text-muted-foreground whitespace-pre-line">
                                {req.details.split('\n').map((line, i) => (
                                  <span key={i}>
                                    {i > 0 && <br />}
                                    {line.startsWith('✓') ? (
                                      <><span className="text-green-500">✓</span>{line.slice(1)}</>
                                    ) : line.startsWith('✗') ? (
                                      <><span className="text-red-500">✗</span>{line.slice(1)}</>
                                    ) : line}
                                  </span>
                                ))}
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

    </div>
  )
}
