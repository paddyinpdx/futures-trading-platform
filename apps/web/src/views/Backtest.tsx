// dprint-ignore-file
// TODO: Fix dprint instability - complex nested ternaries in JSX className attributes
// cause "formatting not stable" errors. Filed issue: https://github.com/dprint/dprint-plugin-typescript/issues/XXX
import React, { useState, useEffect, useCallback, useMemo } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Settings, PlayCircle, Database, ArrowRight, RefreshCw, FileJson, BarChart3, AlertTriangle } from 'lucide-react'
import { api } from '@/api/client'
import { useSystemStore } from '@/stores/useSystemStore'
import { formatExitReason, getExitReasonBadgeColor } from '@/utils/exitReasons'
import type { TradingProfile, DataAvailabilityResponse, BacktestRun, BacktestRequest } from '@/api/types'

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

interface BacktestResult {
  run_id?: string
  date?: string
  date_range?: { start: string; end: string; days: number }
  params: Record<string, unknown>
  alerts_processed: number
  alerts_by_source?: Record<string, number>
  alerts_skipped: number
  open_count?: number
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
    open_count?: number
    win_rate?: number
    tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
    exit_breakdown?: Record<string, number>
    breakeven_count?: number
  }>
  trade_log?: string[]
  trades_detail?: Record<string, unknown>[]
  // Aggregate exit stats
  exit_breakdown?: Record<string, number>
  breakeven_count?: number
  // Price data coverage per day
  price_coverage?: Array<{
    date: string
    expected_points: number
    covered_points: number
    coverage_pct: number
    check_range: string
    significant_gaps: Array<{ start: string; end: string; duration: string; missing_points: number; trades_open?: string[] }>
    minor_gap_count: number
    minor_missing_points: number
  }>
  // Per-day equity metrics (max profit, max drawdown, curve)
  equity_metrics?: Record<string, {
    max_profit: number
    max_profit_ts: number | null
    max_drawdown: number
    max_drawdown_ts: number | null
    final_pnl: number
    curve: [number, number][]
  }>
}

// localStorage keys
const BACKTEST_SELECTED_PROFILE_KEY = 'backtest-selected-profile'

// Legacy keys to clean up
const LEGACY_KEYS = [
  'keryx_backtest_run_id',
  'keryx_backtest_selected_profile_tab',
  'keryx_backtest_state',
  'backtest-run-id', // No longer storing run ID - always fetch latest
]

export function Backtest() {
  const { setActiveTab, enterHistoricalMode } = useSystemStore()

  // Clean up legacy localStorage keys on mount
  useEffect(() => {
    LEGACY_KEYS.forEach(key => localStorage.removeItem(key))
  }, [])

  // Loading state for initial fetch of latest run
  const [isRehydrating, setIsRehydrating] = useState(true)

  // Date selection state - will be rehydrated from saved run or set to most recent trading day
  const [startDate, setStartDate] = useState<string>(getToday())
  const [endDate, setEndDate] = useState<string>(getToday())

  // UI state
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string>('')
  const abortControllerRef = React.useRef<AbortController | null>(null)
  // Track if user has manually changed dates (for future use)
  const [, setDatesChangedByUser] = useState(false)
  const [resultsTab, setResultsTab] = useState<'profile' | 'latest' | 'datacheck'>('datacheck')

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
      // Use pre-computed cumulative aggregate from backend (chained daily curves)
      const aggregate = result.equity_metrics?.['_aggregate']
      const aggMaxProfit = aggregate?.max_profit ?? null
      const aggMaxDrawdown = aggregate?.max_drawdown ?? null
      return {
        alerts: result.alerts_processed,
        trades: result.total_trades,
        openCount: result.open_count || 0,
        wins: result.wins,
        losses: result.losses,
        winRate: result.win_rate,
        points: result.total_points,
        pnl: aggregate?.final_pnl ?? result.total_pnl_dollars,
        tagAnalysis: result.tag_analysis || {},
        exitBreakdown: result.exit_breakdown || {},
        breakevenCount: result.breakeven_count || 0,
        maxProfit: aggMaxProfit,
        maxDrawdown: aggMaxDrawdown,
        maxProfitTs: null as number | null,
        maxDrawdownTs: null as number | null,
      }
    }

    const dayResult = result.daily_results.find(d => d.date === selectedDay)
    if (!dayResult) return null

    // Get equity metrics for this specific day
    const dayEquity = result.equity_metrics?.[selectedDay]

    return {
      alerts: dayResult.alerts_processed || 0,
      trades: dayResult.trades,
      openCount: dayResult.open_count || 0,
      wins: dayResult.wins,
      losses: dayResult.losses,
      winRate: dayResult.win_rate ?? 0,  // Use API value (excludes breakeven)
      points: dayResult.points || 0,
      pnl: dayEquity?.final_pnl ?? dayResult.pnl_dollars,
      tagAnalysis: dayResult.tag_analysis || {},
      exitBreakdown: dayResult.exit_breakdown || {},
      breakevenCount: dayResult.breakeven_count || 0,
      maxProfit: dayEquity?.max_profit ?? null,
      maxDrawdown: dayEquity?.max_drawdown ?? null,
      maxProfitTs: dayEquity?.max_profit_ts ?? null,
      maxDrawdownTs: dayEquity?.max_drawdown_ts ?? null,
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
  const [availabilityCheckedAt, setAvailabilityCheckedAt] = useState<string | null>(null)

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

  // State to hold the current run ID and completed_at (for profile snapshot tab)
  const [currentRunId, setCurrentRunId] = useState<string | null>(null)
  const [currentRunCompletedAt, setCurrentRunCompletedAt] = useState<string | null>(null)

  // Initialize page on mount - always fetch latest completed run
  useEffect(() => {
    const initialize = async () => {
      // Always fetch profiles first
      const profilesData = await api.getTradingProfiles()
      setProfiles(profilesData.profiles)

      // Try to fetch the latest completed backtest run
      try {
        const runsResponse = await api.getBacktestRuns(1, 0, 'completed')
        const latestRun = runsResponse.runs[0] as BacktestRun | undefined

        if (latestRun) {
          // Store the run ID and completed_at for profile snapshot tab
          setCurrentRunId(latestRun.id)
          setCurrentRunCompletedAt(latestRun.completed_at || null)

          // Populate UI state from the run
          setStartDate(latestRun.date_range_start)
          setEndDate(latestRun.date_range_end)

          // Fetch daily stats via /trades/stats - SINGLE SOURCE OF TRUTH
          // Generate dates in the range
          const dates: string[] = []
          const start = new Date(latestRun.date_range_start)
          const end = new Date(latestRun.date_range_end)
          for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
            dates.push(d.toISOString().split('T')[0])
          }

          // Fetch stats for each date in parallel
          const statsPromises = dates.map(date =>
            api.getTradeStats(date).catch(() => null)
          )
          const statsResults = await Promise.all(statsPromises)

          // Build daily results from stats responses
          const dailyResults = statsResults
            .filter((s): s is NonNullable<typeof s> => s !== null && s.total_trades > 0)
            .map(stats => ({
              date: stats.date,
              trades: stats.total_trades,
              wins: stats.wins,
              losses: stats.losses,
              pnl_dollars: stats.total_pnl_dollars,
              points: stats.total_points,
              win_rate: stats.win_rate,
              exit_breakdown: stats.exit_breakdown,
              tag_analysis: stats.tag_analysis,
              breakeven_count: stats.breakeven_count,
              alerts_processed: (stats.alerts_total || 0) - (stats.alerts_skipped || 0),
              open_count: stats.open_count || 0,
            }))

          // Aggregate totals from daily stats
          const totalTrades = dailyResults.reduce((sum, d) => sum + d.trades, 0)
          const totalWins = dailyResults.reduce((sum, d) => sum + d.wins, 0)
          const totalLosses = dailyResults.reduce((sum, d) => sum + d.losses, 0)
          const totalPnl = dailyResults.reduce((sum, d) => sum + d.pnl_dollars, 0)
          const totalPoints = dailyResults.reduce((sum, d) => sum + d.points, 0)
          const totalBreakeven = dailyResults.reduce((sum, d) => sum + (d.breakeven_count || 0), 0)
          const totalAlerts = dailyResults.reduce((sum, d) => sum + (d.alerts_processed || 0), 0)
          // Open count: use max (each day reports total open for the run, not per-day)
          const totalOpen = Math.max(0, ...dailyResults.map(d => d.open_count || 0))

          // Aggregate exit breakdown
          const exitBreakdown: Record<string, number> = {}
          dailyResults.forEach(d => {
            Object.entries(d.exit_breakdown || {}).forEach(([reason, count]) => {
              exitBreakdown[reason] = (exitBreakdown[reason] || 0) + count
            })
          })

          // Aggregate tag analysis
          const tagAnalysis: Record<string, { count: number; wins: number; total_pnl: number }> = {}
          dailyResults.forEach(d => {
            Object.entries(d.tag_analysis || {}).forEach(([tag, stats]) => {
              if (!tagAnalysis[tag]) {
                tagAnalysis[tag] = { count: 0, wins: 0, total_pnl: 0 }
              }
              tagAnalysis[tag].count += stats.count
              tagAnalysis[tag].wins += stats.wins
              tagAnalysis[tag].total_pnl += stats.total_pnl
            })
          })

          // Win rate excludes breakeven (only wins vs losses) - matches API formula
          const decidedTrades = totalWins + totalLosses
          const results: BacktestResult = {
            run_id: latestRun.id,
            total_trades: totalTrades,
            wins: totalWins,
            losses: totalLosses,
            win_rate: decidedTrades > 0 ? Math.round(100 * totalWins / decidedTrades) : 0,
            total_pnl_dollars: totalPnl,
            total_points: totalPoints,
            alerts_processed: totalAlerts,
            open_count: totalOpen,
            exit_breakdown: exitBreakdown,
            tag_analysis: tagAnalysis,
            breakeven_count: totalBreakeven,
            daily_results: dailyResults,
            date_range: latestRun.date_range_start !== latestRun.date_range_end ? {
              start: latestRun.date_range_start,
              end: latestRun.date_range_end,
              days: dailyResults.length
            } : undefined,
          }

          // Rehydrate price coverage from stored data_availability
          if (latestRun.data_availability?.price_coverage) {
            results.price_coverage = latestRun.data_availability.price_coverage
          }

          // Rehydrate equity metrics from stored run
          if (latestRun.equity_metrics) {
            results.equity_metrics = latestRun.equity_metrics as BacktestResult['equity_metrics']
          }

          setResult(results)

          if (latestRun.profile_name) {
            setSelectedProfile(latestRun.profile_name)
          }

          setResultsTab('latest')
          setIsRehydrating(false)
          return
        }
      } catch (err) {
        console.error('Failed to fetch latest run:', err)
      }

      // No completed runs found - set defaults
      // Auto-select BACKTEST or DEFAULT profile
      if (profilesData.profiles.length > 0) {
        const backtestProfile = profilesData.profiles.find(p => p.name === 'BACKTEST')
        const defaultProfile = profilesData.profiles.find(p => p.name === 'DEFAULT')
        if (backtestProfile) {
          setSelectedProfile(backtestProfile.name)
        } else if (defaultProfile) {
          setSelectedProfile(defaultProfile.name)
        } else {
          setSelectedProfile(profilesData.profiles[0].name)
        }
      }

      // Find most recent trading day
      const ticker = profilesData.profiles[0]?.settings?.position?.ticker || 'SPY'
      const recentTradingDay = await getMostRecentTradingDay(ticker)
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
  useEffect(() => {
    if (resultsTab !== 'profile') return

    if (!currentRunId) {
      setConfigSnapshot(null)
      return
    }

    const fetchConfigSnapshot = async () => {
      setConfigSnapshotLoading(true)
      try {
        const run = await api.getBacktestRun(currentRunId)
        setConfigSnapshot(run.config_snapshot)
      } catch (err) {
        console.error('Failed to fetch config snapshot:', err)
        setConfigSnapshot(null)
      } finally {
        setConfigSnapshotLoading(false)
      }
    }

    fetchConfigSnapshot()
  }, [resultsTab, currentRunId])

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
      setAvailabilityCheckedAt(new Date().toISOString())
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
    setCurrentRunId(null)

    // Create AbortController for this run
    const controller = new AbortController()
    abortControllerRef.current = controller

    // Determine if this is a single-day or date-range backtest
    const isSingleDay = startDate === endDate

    try {
      const requestBody: BacktestRequest = isSingleDay
        ? { profile_name: selectedProfile, date: startDate }
        : { profile_name: selectedProfile, date_range: { start: startDate, end: endDate } }

      const data = await api.runBacktest(requestBody, controller.signal)

      if (data.error) {
        setError(data.error)
      } else {
        // Store run_id and completion timestamp for header display
        if (data.run_id) {
          setCurrentRunId(data.run_id)
          setCurrentRunCompletedAt(new Date().toISOString())
        }

        // Backtest response is minimal - fetch stats from /trades/stats (SINGLE SOURCE OF TRUTH)
        const dateStart = data.date_range_start || startDate
        const dateEnd = data.date_range_end || endDate

        // Generate dates in the range
        const dates: string[] = []
        const start = new Date(dateStart)
        const end = new Date(dateEnd)
        for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
          dates.push(d.toISOString().split('T')[0])
        }

        // Fetch stats for each date in parallel
        const statsPromises = dates.map(date =>
          api.getTradeStats(date).catch(() => null)
        )
        const statsResults = await Promise.all(statsPromises)

        // Build daily results from stats responses
        const dailyResults = statsResults
          .filter((s): s is NonNullable<typeof s> => s !== null && s.total_trades > 0)
          .map(stats => ({
            date: stats.date,
            trades: stats.total_trades,
            wins: stats.wins,
            losses: stats.losses,
            pnl_dollars: stats.total_pnl_dollars,
            points: stats.total_points,
            win_rate: stats.win_rate,
            exit_breakdown: stats.exit_breakdown,
            tag_analysis: stats.tag_analysis,
            breakeven_count: stats.breakeven_count,
            alerts_processed: (stats.alerts_total || 0) - (stats.alerts_skipped || 0),
            open_count: stats.open_count || 0,
          }))

        // Aggregate totals from daily stats
        const totalTrades = dailyResults.reduce((sum, d) => sum + d.trades, 0)
        const totalWins = dailyResults.reduce((sum, d) => sum + d.wins, 0)
        const totalLosses = dailyResults.reduce((sum, d) => sum + d.losses, 0)
        const totalPnl = dailyResults.reduce((sum, d) => sum + d.pnl_dollars, 0)
        const totalPoints = dailyResults.reduce((sum, d) => sum + d.points, 0)
        const totalBreakeven = dailyResults.reduce((sum, d) => sum + (d.breakeven_count || 0), 0)
        const totalAlerts = dailyResults.reduce((sum, d) => sum + (d.alerts_processed || 0), 0)
        // Open count: use max (each day reports total open for the run, not per-day)
        const totalOpen = Math.max(0, ...dailyResults.map(d => d.open_count || 0))

        // Aggregate exit breakdown
        const exitBreakdown: Record<string, number> = {}
        dailyResults.forEach(d => {
          Object.entries(d.exit_breakdown || {}).forEach(([reason, count]) => {
            exitBreakdown[reason] = (exitBreakdown[reason] || 0) + count
          })
        })

        // Aggregate tag analysis
        const tagAnalysis: Record<string, { count: number; wins: number; total_pnl: number }> = {}
        dailyResults.forEach(d => {
          Object.entries(d.tag_analysis || {}).forEach(([tag, stats]) => {
            if (!tagAnalysis[tag]) {
              tagAnalysis[tag] = { count: 0, wins: 0, total_pnl: 0 }
            }
            tagAnalysis[tag].count += stats.count
            tagAnalysis[tag].wins += stats.wins
            tagAnalysis[tag].total_pnl += stats.total_pnl
          })
        })

        // Calculate win rate properly (exclude breakeven)
        const decidedTrades = totalWins + totalLosses
        const winRate = decidedTrades > 0 ? Math.round(100 * totalWins / decidedTrades) : 0

        const results: BacktestResult = {
          run_id: data.run_id,
          total_trades: totalTrades,
          wins: totalWins,
          losses: totalLosses,
          win_rate: winRate,
          total_pnl_dollars: totalPnl,
          total_points: totalPoints,
          alerts_processed: totalAlerts,
          open_count: totalOpen,
          exit_breakdown: exitBreakdown,
          tag_analysis: tagAnalysis,
          breakeven_count: totalBreakeven,
          daily_results: dailyResults,
          date_range: dateStart !== dateEnd ? {
            start: dateStart,
            end: dateEnd,
            days: dailyResults.length
          } : undefined,
          price_coverage: data.price_coverage,
        }

        // Fetch equity metrics from the completed run record
        if (data.run_id) {
          try {
            const run = await api.getBacktestRun(data.run_id)
            if (run.equity_metrics) {
              results.equity_metrics = run.equity_metrics as BacktestResult['equity_metrics']
            }
          } catch {
            // Non-critical - equity metrics are optional
          }
        }

        setResult(results)

        // Enter historical mode with first day's P&L
        const firstDayPnL = dailyResults[0]?.pnl_dollars ?? 0
        enterHistoricalMode(startDate, selectedProfile, firstDayPnL)
      }

    } catch (err) {
      // Don't show error for user-initiated abort
      if (err instanceof Error && err.name === 'AbortError') {
        console.log('Backtest stopped by user')
        return
      }
      console.error('Backtest failed:', err)
      setError(err instanceof Error ? err.message : 'Backtest failed')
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
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-sm font-semibold shrink-0">Trading Profile</h3>
                  <Select
                    value={selectedProfile}
                    onChange={(e) => setSelectedProfile(e.target.value)}
                    disabled={loading || isRehydrating}
                    className="h-8 py-1 text-sm flex-1 min-w-0"
                  >
                    {profiles.length === 0 && (
                      <option value="">No profiles</option>
                    )}
                    {profiles.map((profile) => (
                      <option key={profile.name} value={profile.name}>
                        {profile.name}
                      </option>
                    ))}
                  </Select>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setActiveTab('profiles')}
                    className="flex items-center gap-1 h-8 text-xs shrink-0"
                  >
                    <Settings className="w-3 h-3" />
                    Manage
                  </Button>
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
          <div className="flex items-center mb-4">
            <Tabs>
              <TabsList>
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
                <TabsTrigger
                  active={resultsTab === 'profile'}
                  onClick={() => setResultsTab('profile')}
                >
                  <FileJson className="w-3.5 h-3.5 mr-1" />
                  Profile Snapshot
                </TabsTrigger>
              </TabsList>
            </Tabs>
          </div>

          {/* Contextual subtitle */}
          {resultsTab === 'datacheck' ? (
            <div className="flex items-center gap-3 mb-3 -mt-2">
              {availabilityCheckedAt && (
                <span className="text-xs text-muted-foreground">
                  For latest data availability check on {new Date(availabilityCheckedAt).toLocaleString()}
                </span>
              )}
              <Select
                value={selectedProfile}
                onChange={(e) => setSelectedProfile(e.target.value)}
                disabled={loading || isRehydrating}
                className="h-7 py-0.5 text-xs w-auto min-w-[160px]"
              >
                {profiles.map((profile) => (
                  <option key={profile.name} value={profile.name}>
                    {profile.name}
                  </option>
                ))}
              </Select>
              <Button
                onClick={() => runAvailabilityCheck()}
                disabled={availabilityLoading || !startDate || !endDate}
                className="bg-orange-500 hover:bg-orange-600 text-white cursor-pointer px-2 py-1 h-7 gap-[3px] shrink-0"
                size="sm"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                <Database className="w-3.5 h-3.5" />
              </Button>
            </div>
          ) : (
            currentRunCompletedAt && (
              <div className="text-xs text-muted-foreground mb-3 -mt-2 flex items-center gap-2">
                For latest backtest run on {new Date(currentRunCompletedAt).toLocaleString()}
                {currentRunId && (
                  <span
                    className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-purple-500/10 text-purple-400 border border-purple-500/20 cursor-pointer hover:text-purple-300 transition-colors"
                    onClick={() => navigator.clipboard.writeText(currentRunId)}
                    title={`Backtest: ${currentRunId}`}
                  >
                    BT: {currentRunId.substring(0, 8)}
                  </span>
                )}
              </div>
            )
          )}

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
                        <span className="font-medium">{displayedStats.trades}{displayedStats.openCount > 0 ? <span className="text-yellow-500 ml-1">({displayedStats.openCount} open)</span> : ''}</span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">W/L/BE:</span>
                        <span className="font-medium">
                          {displayedStats.wins}/{displayedStats.losses}/{displayedStats.trades - displayedStats.wins - displayedStats.losses}
                        </span>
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
                      {displayedStats.maxProfit != null && displayedStats.maxProfit > 0 && (
                        <>
                          <div className="text-border">|</div>
                          <div className="flex items-center gap-2" title={displayedStats.maxProfitTs ? `at ${new Date(displayedStats.maxProfitTs).toLocaleTimeString()}` : undefined}>
                            <span className="text-muted-foreground">Peak:</span>
                            <span className="font-medium text-green-500">+${displayedStats.maxProfit.toFixed(0)}</span>
                          </div>
                        </>
                      )}
                      {displayedStats.maxDrawdown != null && displayedStats.maxDrawdown < 0 && (
                        <>
                          <div className="text-border">|</div>
                          <div className="flex items-center gap-2" title={displayedStats.maxDrawdownTs ? `at ${new Date(displayedStats.maxDrawdownTs).toLocaleTimeString()}` : undefined}>
                            <span className="text-muted-foreground">Max DD:</span>
                            <span className="font-medium text-red-500">${displayedStats.maxDrawdown.toFixed(0)}</span>
                          </div>
                        </>
                      )}
                    </div>
                  </div>

                  {/* Price Coverage Report */}
                  {result.price_coverage && result.price_coverage.length > 0 && (() => {
                    const totalExpected = result.price_coverage!.reduce((s, d) => s + d.expected_points, 0)
                    const totalCovered = result.price_coverage!.reduce((s, d) => s + d.covered_points, 0)
                    const overallPct = totalExpected > 0 ? (100 * totalCovered / totalExpected).toFixed(1) : '100.0'
                    const totalSigGaps = result.price_coverage!.reduce((s, d) => s + d.significant_gaps.length, 0)
                    const isHighCoverage = parseFloat(overallPct) >= 95

                    if (isHighCoverage) return (
                      <details className="p-4 rounded-lg border border-green-500/30 bg-green-500/5">
                        <summary className="cursor-pointer text-sm font-medium text-green-500">
                          Price coverage for days which had trades open: {overallPct}% ({totalCovered.toLocaleString()}/{totalExpected.toLocaleString()} points)
                        </summary>
                        <div className="mt-3 space-y-3 text-xs">
                          {result.price_coverage!.map((day, di) => (
                            <div key={di}>
                              <div className="font-medium text-muted-foreground mb-1">
                                {day.date} — {day.coverage_pct}% ({day.check_range})
                              </div>
                              {day.significant_gaps.length > 0 && (
                                <div className="ml-3 space-y-0.5 text-muted-foreground">
                                  {day.significant_gaps.map((g, gi) => (
                                    <div key={gi}>
                                      {g.start} – {g.end} ({g.duration})
                                      {g.trades_open && g.trades_open.length > 0 && (
                                        <span className="text-red-400 ml-2">
                                          — {g.trades_open.join(', ')} open
                                        </span>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              )}
                              {day.minor_gap_count > 0 && (
                                <div className="ml-3 text-muted-foreground/60">
                                  + {day.minor_gap_count} minor gap{day.minor_gap_count !== 1 ? 's' : ''} ≤ 30s ({day.minor_missing_points} points)
                                </div>
                              )}
                            </div>
                          ))}
                        </div>
                      </details>
                    )

                    return (
                      <details className="p-4 rounded-lg border border-yellow-500/30 bg-yellow-500/5">
                        <summary className="cursor-pointer text-sm font-medium text-yellow-500 flex items-center gap-2">
                          <AlertTriangle className="h-4 w-4" />
                          Price coverage for days which had trades open: {overallPct}% ({totalCovered.toLocaleString()}/{totalExpected.toLocaleString()} points){totalSigGaps > 0 && ` — ${totalSigGaps} gap${totalSigGaps !== 1 ? 's' : ''} > 30s`}
                        </summary>
                        <div className="mt-3 space-y-3 text-xs">
                          {result.price_coverage!.map((day, di) => (
                            <div key={di}>
                              <div className="font-medium text-muted-foreground mb-1">
                                {day.date} — {day.coverage_pct}% ({day.check_range})
                              </div>
                              {day.significant_gaps.length > 0 && (
                                <div className="ml-3 space-y-0.5 text-muted-foreground">
                                  {day.significant_gaps.map((g, gi) => (
                                    <div key={gi}>
                                      {g.start} – {g.end} ({g.duration})
                                      {g.trades_open && g.trades_open.length > 0 && (
                                        <span className="text-red-400 ml-2">
                                          — {g.trades_open.join(', ')} open
                                        </span>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              )}
                              {day.minor_gap_count > 0 && (
                                <div className="ml-3 text-muted-foreground/60">
                                  + {day.minor_gap_count} minor gap{day.minor_gap_count !== 1 ? 's' : ''} ≤ 30s ({day.minor_missing_points} points)
                                </div>
                              )}
                            </div>
                          ))}
                        </div>
                      </details>
                    )
                  })()}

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
                            <Badge key={reason} variant="outline" className={`text-xs ${getExitReasonBadgeColor(reason)}`}>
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
                        {result.daily_results.map((day) => {
                          const dayEquity = result.equity_metrics?.[day.date]
                          const pnl = dayEquity?.final_pnl ?? day.pnl_dollars
                          const peakStr = dayEquity && dayEquity.max_profit > 0 ? ` | Peak +$${dayEquity.max_profit.toFixed(0)}` : ''
                          const ddStr = dayEquity && dayEquity.max_drawdown < 0 ? ` | DD $${dayEquity.max_drawdown.toFixed(0)}` : ''
                          return (
                            <option key={day.date} value={day.date}>
                              {day.date} — {day.trades} trades, ${pnl >= 0 ? '+' : ''}{pnl}{peakStr}{ddStr}
                            </option>
                          )
                        })}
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
                            const alertReq = availabilityResult.requirements.find(r => r.data_type === 'trade_alerts')
                            const days = alertReq?.expected || 1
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
                          <th className="text-left p-2">Details</th>
                        </tr>
                      </thead>
                      <tbody>
                        {availabilityResult.requirements.map((req, idx) => {
                          // Format requirement name
                          const baseType = req.data_type === 'trade_alerts' ? 'Trade Alerts' :
                                          req.data_type.charAt(0).toUpperCase() + req.data_type.slice(1)
                          // For levels with source indicators (KDL, MPL, MA), format as "Levels (KDL)"
                          const levelSources = ['KDL', 'MPL', 'MA']
                          const reqName = req.name && levelSources.includes(req.name) ? `${baseType} (${req.name})` : baseType

                          return (
                            <tr key={idx} className="border-t">
                              <td className="p-2 font-medium">{reqName}</td>
                              <td className="p-2 text-muted-foreground whitespace-pre-line">
                                {req.details.split('\n').map((line, i) => (
                                  <span key={i}>
                                    {i > 0 && <br />}
                                    {line}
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
