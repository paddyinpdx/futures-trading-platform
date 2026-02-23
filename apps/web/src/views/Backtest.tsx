// dprint-ignore-file
// TODO: Fix dprint instability - complex nested ternaries in JSX className attributes
// cause "formatting not stable" errors. Filed issue: https://github.com/dprint/dprint-plugin-typescript/issues/XXX
import React, { useState, useEffect, useCallback, useMemo } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Settings, PlayCircle, Database, ArrowRight, RefreshCw, FileJson, BarChart3, AlertTriangle, ArrowUpDown, Loader2, Download } from 'lucide-react'
import { api } from '@/api/client'
import { useSystemStore } from '@/stores/useSystemStore'
import { useBacktestStore } from '@/stores/useBacktestStore'
import { StatsGrid } from '@/components/trading/StatsGrid'
import { TradeBreakdownCard } from '@/components/trading/TradeBreakdownCard'
import { SourcePerformanceCard } from '@/components/trading/SourcePerformanceCard'
import { TimeOfDayCard } from '@/components/trading/TimeOfDayCard'
import { StatusDot } from '@/components/common/ConnectionStatus'
import { LEVEL_DISPLAY_NAMES } from '@/lib/utils'
import type { TradingProfile, DataAvailabilityResponse, BacktestRun, BacktestRequest } from '@/api/types'
import type { BacktestResult, BacktestSummary, ContextDataDay } from '@/types/backtest'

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

/**
 * Build a BacktestResult from a BacktestRun's persisted summary.
 * Used for instant page loads (no per-day API calls needed).
 */
function buildResultFromSummary(run: BacktestRun, summary: BacktestSummary): BacktestResult {
  const totalTrades = summary.total_trades ?? 0
  const wins = summary.wins ?? 0
  const losses = summary.losses ?? 0
  const decidedTrades = wins + losses
  const results: BacktestResult = {
    run_id: run.id,
    total_trades: totalTrades,
    wins,
    losses,
    win_rate: summary.win_rate ?? (decidedTrades > 0 ? Math.round(100 * wins / decidedTrades) : 0),
    total_pnl_dollars: summary.total_pnl_dollars ?? 0,
    total_points: summary.total_points ?? 0,
    avg_win_dollars: summary.avg_win_dollars,
    avg_loss_dollars: summary.avg_loss_dollars,
    profit_factor: summary.profit_factor,
    alerts_processed: 0,
    exit_breakdown: summary.exit_breakdown,
    source_breakdown: summary.source_breakdown,
    disqual_breakdown: summary.disqual_breakdown,
    source_performance: summary.source_performance,
    time_of_day_analysis: summary.time_of_day_analysis,
    tag_analysis: summary.tag_analysis,
    daily_results: summary.daily_results?.map((d) => ({
      ...d,
      trades: d.total_trades ?? 0,
      pnl_dollars: d.total_pnl_dollars ?? 0,
      points: d.total_points ?? 0,
      disqual_count: d.disqual_count,
      max_open: d.max_open,
    })) as BacktestResult['daily_results'],
    date_range: run.date_range_start !== run.date_range_end ? {
      start: run.date_range_start,
      end: run.date_range_end,
      days: summary.daily_results?.length ?? 0
    } : undefined,
  }

  // Rehydrate price coverage from stored data_availability
  if (run.data_availability?.price_coverage) {
    results.price_coverage = run.data_availability.price_coverage
  }
  // Rehydrate context data from stored data_availability
  if (run.data_availability?.context_data) {
    results.context_data = run.data_availability.context_data
  }
  // Rehydrate equity metrics
  if (run.equity_metrics) {
    results.equity_metrics = run.equity_metrics as BacktestResult['equity_metrics']
  }

  return results
}

/** Extract enabled alert type acronyms from a run's config_snapshot. */
function getEnabledAlertTypes(configSnapshot: Record<string, unknown>): string[] {
  const qual = configSnapshot?.qualification as Record<string, unknown> | undefined
  const alertTypes = qual?.alert_types as Record<string, { enabled?: boolean }> | undefined
  if (!alertTypes) return []
  const ORDER = ['rev', 'mac', 'orb', 'fvgrev', 'fvgmo', 'hls']
  return ORDER.filter(key => alertTypes[key]?.enabled).map(k => k.toUpperCase())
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

  // Zustand store for cross-tab-navigation caching
  const store = useBacktestStore()
  const {
    result, currentRunId, currentRunCompletedAt,
    startDate, endDate, selectedProfile, resultsTab,
    selectedDay, configSnapshot, recentRuns,
  } = store

  // Clean up legacy localStorage keys on mount
  useEffect(() => {
    LEGACY_KEYS.forEach(key => localStorage.removeItem(key))
  }, [])

  // Loading state for initial fetch of latest run
  const [isRehydrating, setIsRehydrating] = useState(!store.result)
  const [rehydratingInfo] = useState<string | null>(null)

  // UI state
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string>('')
  const abortControllerRef = React.useRef<AbortController | null>(null)
  // Track if user has manually changed dates (for future use)
  const [, setDatesChangedByUser] = useState(false)

  // Prior run selection (dropdown value before clicking Load)
  const [selectedPriorRunId, setSelectedPriorRunId] = useState<string>('')

  // Profile snapshot state (fetched on-demand)
  const [configSnapshotLoading, setConfigSnapshotLoading] = useState(false)

  // Source filter state for cross-filtering Time of Day by source
  // Reset when selectedDay changes
  const [selectedSource, setSelectedSource] = useState<string | null>(null)
  const prevSelectedDay = React.useRef(selectedDay)
  useEffect(() => {
    if (prevSelectedDay.current !== selectedDay) {
      setSelectedSource(null)
      prevSelectedDay.current = selectedDay
    }
  }, [selectedDay])

  // Sort state for daily results table
  type DaySortField = 'date' | 'trades' | 'disqual' | 'maxOpen' | 'wins' | 'winRate' | 'points' | 'pnl' | 'peak' | 'drawdown'
  const [daySortField, setDaySortField] = useState<DaySortField>('pnl')
  const [daySortAsc, setDaySortAsc] = useState(true)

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
        pnl: result.total_pnl_dollars,
        tagAnalysis: result.tag_analysis || {},
        sourcePerformance: result.source_performance || {},
        timeOfDayAnalysis: result.time_of_day_analysis || {},
        exitBreakdown: result.exit_breakdown || {},
        sourceBreakdown: result.source_breakdown || {},
        disqualBreakdown: result.disqual_breakdown,
        tradeSummaries: result.trade_summaries || [],
        maxProfit: aggMaxProfit,
        maxProfitPoints: aggregate?.max_profit_points ?? null,
        maxDrawdown: aggMaxDrawdown,
        maxDrawdownPoints: aggregate?.max_drawdown_points ?? null,
        maxProfitTs: null as number | null,
        maxDrawdownTs: null as number | null,
        circuitBreaker: aggregate?.circuit_breaker_count
          ? { triggered: true, dayCount: aggregate.circuit_breaker_count }
          : null,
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
      winRate: dayResult.win_rate ?? 0,
      points: dayResult.points || 0,
      pnl: dayResult.pnl_dollars,
      tagAnalysis: dayResult.tag_analysis || {},
      sourcePerformance: dayResult.source_performance || {},
      timeOfDayAnalysis: dayResult.time_of_day_analysis || {},
      exitBreakdown: dayResult.exit_breakdown || {},
      sourceBreakdown: dayResult.source_breakdown || {},
      tradeSummaries: dayResult.trade_summaries || [],
      maxProfit: dayEquity?.max_profit ?? null,
      maxProfitPoints: dayEquity?.max_profit_points ?? null,
      maxDrawdown: dayEquity?.max_drawdown ?? null,
      maxDrawdownPoints: dayEquity?.max_drawdown_points ?? null,
      maxProfitTs: dayEquity?.max_profit_ts ?? null,
      maxDrawdownTs: dayEquity?.max_drawdown_ts ?? null,
      circuitBreaker: dayEquity?.circuit_breaker?.triggered
        ? {
            triggered: true,
            triggeredAt: dayEquity.circuit_breaker.triggered_at,
            tradesClosed: dayEquity.circuit_breaker.trades_closed,
            pnlAtTrigger: dayEquity.circuit_breaker.daily_pnl_at_trigger,
          }
        : null,
    }
  }, [result, selectedDay])

  // Compute filtered time-of-day stats when a source is selected
  const filteredTimeOfDay = useMemo(() => {
    if (!selectedSource || !displayedStats) return null

    const summaries = displayedStats.tradeSummaries.filter(
      t => t.alert_source === selectedSource
    )
    if (summaries.length === 0) return {}

    // Group by hour and compute stats
    const byHour: Record<string, { count: number; wins: number; total_pnl: number; total_points: number }> = {}
    for (const t of summaries) {
      const d = new Date(t.opened_at)
      const hour = `${String(d.getHours()).padStart(2, '0')}:00`
      if (!byHour[hour]) {
        byHour[hour] = { count: 0, wins: 0, total_pnl: 0, total_points: 0 }
      }
      byHour[hour].count += 1
      if (t.pnl_dollars > 0) byHour[hour].wins += 1
      byHour[hour].total_pnl += t.pnl_dollars
      byHour[hour].total_points += t.pnl_points
    }

    // Compute derived fields
    const result: Record<string, { count: number; wins: number; win_rate: number; total_pnl: number; avg_pnl: number; total_points: number; avg_points: number; by_source?: Record<string, number> }> = {}
    for (const [hour, s] of Object.entries(byHour)) {
      result[hour] = {
        count: s.count,
        wins: s.wins,
        win_rate: s.count > 0 ? Math.round(100 * s.wins / s.count) : 0,
        total_pnl: Math.round(s.total_pnl * 100) / 100,
        avg_pnl: s.count > 0 ? Math.round(s.total_pnl / s.count * 100) / 100 : 0,
        total_points: Math.round(s.total_points * 100) / 100,
        avg_points: s.count > 0 ? Math.round(s.total_points / s.count * 100) / 100 : 0,
        by_source: { [selectedSource]: s.count },
      }
    }
    return result
  }, [selectedSource, displayedStats])

  // Profile selection (single profile) — always re-fetched, may have changed
  const [profiles, setProfiles] = useState<TradingProfile[]>([])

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

  // Initialize page on mount - use cached store data or fetch from API
  useEffect(() => {
    const initialize = async () => {
      // If store has cached results, just refresh profiles
      if (store.result && store.currentRunId) {
        const profilesData = await api.getTradingProfiles()
        setProfiles(profilesData.profiles)
        setIsRehydrating(false)
        return
      }

      // Fetch profiles + recent runs in parallel
      const [profilesData, runsResponse] = await Promise.all([
        api.getTradingProfiles(),
        api.getBacktestRuns(20, 0, 'completed', true).catch(() => ({ runs: [] as BacktestRun[], total: 0 })),
      ])
      setProfiles(profilesData.profiles)
      store.setRecentRuns(runsResponse.runs)

      const latestRunMeta = runsResponse.runs[0] as BacktestRun | undefined

      if (latestRunMeta) {
        // Populate store state from lightweight metadata
        store.setDateRange(latestRunMeta.date_range_start, latestRunMeta.date_range_end)
        if (latestRunMeta.profile_name) {
          store.setSelectedProfile(latestRunMeta.profile_name)
        }

        // Fetch the full run to get the complete summary for rendering
        try {
          const fullRun = await api.getBacktestRun(latestRunMeta.id)
          if (fullRun.summary) {
            const results = buildResultFromSummary(fullRun, fullRun.summary)
            store.setResult(results, fullRun.id, fullRun.completed_at || null)
          }
        } catch (err) {
          console.error('Failed to fetch full run:', err)
        }

        store.setResultsTab('latest')
        setIsRehydrating(false)
        return
      }

      // No completed runs found - set defaults
      // Auto-select BACKTEST or DEFAULT profile
      if (profilesData.profiles.length > 0) {
        const backtestProfile = profilesData.profiles.find(p => p.name === 'BACKTEST')
        const defaultProfile = profilesData.profiles.find(p => p.name === 'DEFAULT')
        if (backtestProfile) {
          store.setSelectedProfile(backtestProfile.name)
        } else if (defaultProfile) {
          store.setSelectedProfile(defaultProfile.name)
        } else {
          store.setSelectedProfile(profilesData.profiles[0].name)
        }
      }

      // Find most recent trading day
      const ticker = profilesData.profiles[0]?.settings?.position?.ticker || 'SPY'
      const recentTradingDay = await getMostRecentTradingDay(ticker)
      store.setDateRange(recentTradingDay, recentTradingDay)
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

  // Handle Excel export download
  const handleExport = useCallback(async (runId: string) => {
    try {
      const blob = await api.exportBacktest(runId)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `backtest_${runId}.xlsx`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } catch (err) {
      console.error('Export failed:', err)
    }
  }, [])

  // Handle loading a prior run from the dropdown
  const handleLoadPriorRun = useCallback(async () => {
    if (!selectedPriorRunId) return
    const runMeta = recentRuns.find(r => r.id === selectedPriorRunId)
    if (!runMeta) return

    setIsRehydrating(true)
    store.setDateRange(runMeta.date_range_start, runMeta.date_range_end)
    store.setSelectedDay('all')
    if (runMeta.profile_name) {
      store.setSelectedProfile(runMeta.profile_name)
    }

    // Fetch full run (the list is lightweight — no full summary/config)
    try {
      const fullRun = await api.getBacktestRun(selectedPriorRunId)
      store.setConfigSnapshot(fullRun.config_snapshot ?? null)
      if (fullRun.summary) {
        const results = buildResultFromSummary(fullRun, fullRun.summary)
        store.setResult(results, fullRun.id, fullRun.completed_at || null)
      } else {
        // Old run without summary — show equity_metrics only
        const partial: BacktestResult = {
          run_id: fullRun.id,
          total_trades: 0, wins: 0, losses: 0, win_rate: 0,
          total_pnl_dollars: 0, total_points: 0,
          alerts_processed: 0,
        }
        if (fullRun.equity_metrics) {
          partial.equity_metrics = fullRun.equity_metrics as BacktestResult['equity_metrics']
        }
        store.setResult(partial, fullRun.id, fullRun.completed_at || null)
      }
    } catch (err) {
      console.error('Failed to load run:', err)
      store.setResult(null, runMeta.id, runMeta.completed_at || null)
    }

    store.setResultsTab('latest')
    setIsRehydrating(false)
  }, [selectedPriorRunId, recentRuns, store])

  // Fetch config snapshot when profile tab is active
  useEffect(() => {
    if (resultsTab !== 'profile') return

    const { setConfigSnapshot } = useBacktestStore.getState()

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
    store.setResultsTab('datacheck')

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
    store.setResult(null)
    store.setResultsTab('latest')
    store.setSelectedDay('all')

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
        // run_id and completedAt will be set via store.setResult below
        const dateStart = data.date_range_start || startDate
        const dateEnd = data.date_range_end || endDate

        let results: BacktestResult

        // Use inline summary from response if available (instant — no DB fetch needed)
        // Falls back to /trades/stats fetch loop for older API responses
        if (data.summary) {
          const s = data.summary
          const dailyResults = (s.daily_results || []).map((d) => ({
            date: d.date,
            trades: d.total_trades || 0,
            wins: d.wins || 0,
            losses: d.losses || 0,
            pnl_dollars: d.total_pnl_dollars || 0,
            points: d.total_points || 0,
            win_rate: d.win_rate || 0,
            disqual_count: d.disqual_count,
            max_open: d.max_open,
            exit_breakdown: d.exit_breakdown || {},
            source_breakdown: d.source_breakdown || {},
            tag_analysis: d.tag_analysis || {},
            source_performance: d.source_performance || {},
            time_of_day_analysis: d.time_of_day_analysis || {},
            trade_summaries: d.trade_summaries || [],
          }))

          const allTradeSummaries = dailyResults.flatMap((d) => d.trade_summaries || [])

          results = {
            run_id: data.run_id,
            total_trades: s.total_trades || 0,
            wins: s.wins || 0,
            losses: s.losses || 0,
            win_rate: s.win_rate || 0,
            total_pnl_dollars: s.total_pnl_dollars || 0,
            total_points: s.total_points || 0,
            alerts_processed: 0,
            exit_breakdown: s.exit_breakdown || {},
            source_breakdown: s.source_breakdown || {},
            disqual_breakdown: s.disqual_breakdown,
            source_performance: s.source_performance || {},
            time_of_day_analysis: s.time_of_day_analysis || {},
            tag_analysis: s.tag_analysis || {},
            daily_results: dailyResults,
            trade_summaries: allTradeSummaries,
            date_range: dateStart !== dateEnd ? {
              start: dateStart,
              end: dateEnd,
              days: dailyResults.length,
            } : undefined,
            price_coverage: data.price_coverage,
            context_data: data.context_data,
          }
        } else {
          // Fallback: fetch stats from /trades/stats (for older API without inline summary)
          const dates: string[] = []
          const start = new Date(dateStart)
          const end = new Date(dateEnd)
          for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
            dates.push(d.toISOString().split('T')[0])
          }

          const statsPromises = dates.map(date =>
            api.getTradeStats(date).catch(() => null)
          )
          const statsResults = await Promise.all(statsPromises)

          const dailyResults = statsResults
            .filter((s): s is NonNullable<typeof s> => s !== null && (s.total_trades > 0 || (s.open_count ?? 0) > 0))
            .map(stats => ({
              date: stats.date,
              trades: stats.total_trades,
              wins: stats.wins,
              losses: stats.losses,
              pnl_dollars: stats.total_pnl_dollars,
              points: stats.total_points,
              win_rate: stats.win_rate,
              exit_breakdown: stats.exit_breakdown,
              source_breakdown: stats.source_breakdown,
              tag_analysis: stats.tag_analysis,
              source_performance: stats.source_performance,
              time_of_day_analysis: stats.time_of_day_analysis,
              alerts_processed: (stats.alerts_total || 0) - (stats.alerts_skipped || 0),
              open_count: stats.open_count || 0,
              trade_summaries: stats.trade_summaries || [],
            }))

          const totalTrades = dailyResults.reduce((sum, d) => sum + d.trades, 0)
          const totalWins = dailyResults.reduce((sum, d) => sum + d.wins, 0)
          const totalLosses = dailyResults.reduce((sum, d) => sum + d.losses, 0)
          const totalPnl = dailyResults.reduce((sum, d) => sum + d.pnl_dollars, 0)
          const totalPoints = dailyResults.reduce((sum, d) => sum + d.points, 0)
          const totalAlerts = dailyResults.reduce((sum, d) => sum + (d.alerts_processed || 0), 0)
          const totalOpen = Math.max(0, ...dailyResults.map(d => d.open_count || 0))
          const allTradeSummaries = dailyResults.flatMap(d => d.trade_summaries || [])

          const exitBreakdown: Record<string, number> = {}
          dailyResults.forEach(d => {
            Object.entries(d.exit_breakdown || {}).forEach(([reason, count]) => {
              exitBreakdown[reason] = (exitBreakdown[reason] || 0) + count
            })
          })

          const sourceBreakdown: Record<string, number> = {}
          dailyResults.forEach(d => {
            Object.entries(d.source_breakdown || {}).forEach(([source, count]) => {
              sourceBreakdown[source] = (sourceBreakdown[source] || 0) + count
            })
          })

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

          const sourcePerformance: Record<string, { count: number; wins: number; losses: number; win_rate: number; total_pnl: number; avg_pnl: number; total_points: number; avg_points: number }> = {}
          dailyResults.forEach(d => {
            Object.entries(d.source_performance || {}).forEach(([source, stats]) => {
              if (!sourcePerformance[source]) {
                sourcePerformance[source] = { count: 0, wins: 0, losses: 0, win_rate: 0, total_pnl: 0, avg_pnl: 0, total_points: 0, avg_points: 0 }
              }
              sourcePerformance[source].count += stats.count
              sourcePerformance[source].wins += stats.wins
              sourcePerformance[source].losses += stats.losses
              sourcePerformance[source].total_pnl += stats.total_pnl
              sourcePerformance[source].total_points += stats.total_points
            })
          })
          Object.values(sourcePerformance).forEach(s => {
            const decided = s.wins + s.losses
            s.win_rate = decided > 0 ? Math.round(100 * s.wins / decided) : 0
            s.avg_pnl = s.count > 0 ? Math.round(s.total_pnl / s.count * 100) / 100 : 0
            s.avg_points = s.count > 0 ? Math.round(s.total_points / s.count * 100) / 100 : 0
          })

          const timeOfDayAnalysis: Record<string, { count: number; wins: number; win_rate: number; total_pnl: number; avg_pnl: number; total_points: number; avg_points: number }> = {}
          dailyResults.forEach(d => {
            Object.entries(d.time_of_day_analysis || {}).forEach(([hour, stats]) => {
              if (!timeOfDayAnalysis[hour]) {
                timeOfDayAnalysis[hour] = { count: 0, wins: 0, win_rate: 0, total_pnl: 0, avg_pnl: 0, total_points: 0, avg_points: 0 }
              }
              timeOfDayAnalysis[hour].count += stats.count
              timeOfDayAnalysis[hour].wins += stats.wins
              timeOfDayAnalysis[hour].total_pnl += stats.total_pnl
              timeOfDayAnalysis[hour].total_points += stats.total_points
            })
          })
          Object.values(timeOfDayAnalysis).forEach(s => {
            s.win_rate = s.count > 0 ? Math.round(100 * s.wins / s.count) : 0
            s.avg_pnl = s.count > 0 ? Math.round(s.total_pnl / s.count * 100) / 100 : 0
            s.avg_points = s.count > 0 ? Math.round(s.total_points / s.count * 100) / 100 : 0
          })

          const decidedTrades = totalWins + totalLosses
          const winRate = decidedTrades > 0 ? Math.round(100 * totalWins / decidedTrades) : 0

          results = {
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
            source_breakdown: sourceBreakdown,
            source_performance: sourcePerformance,
            time_of_day_analysis: timeOfDayAnalysis,
            tag_analysis: tagAnalysis,
            daily_results: dailyResults,
            trade_summaries: allTradeSummaries,
            date_range: dateStart !== dateEnd ? {
              start: dateStart,
              end: dateEnd,
              days: dailyResults.length
            } : undefined,
            price_coverage: data.price_coverage,
            context_data: data.context_data,
          }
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

        store.setResult(results, data.run_id || null, new Date().toISOString())

        // Refresh recent runs list for dropdown
        try {
          const runsResponse = await api.getBacktestRuns(20, 0, 'completed', true)
          store.setRecentRuns(runsResponse.runs)
        } catch {
          // Non-critical — dropdown will update on next page load
        }

        // Enter historical mode with first day's P&L
        const dailyResults = results.daily_results || []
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

  const stopBacktest = async () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
      abortControllerRef.current = null
      setLoading(false)

      // Cancel server-side: look up the running backtest and cancel it
      try {
        const { runs } = await api.getBacktestRuns(1, 0, 'running')
        if (runs.length > 0) {
          await api.cancelBacktestRun(runs[0].id)
        }
      } catch {
        // Best-effort — server may have already finished
      }
    }
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-3xl font-bold">Backtester</h2>
      </div>

      {/* Configuration Bar */}
      <Card className="relative">
        {/* Rehydration Overlay */}
        {isRehydrating && (
          <div className="absolute inset-0 bg-background/80 backdrop-blur-sm z-10 flex items-center justify-center rounded-lg">
            <div className="flex flex-col items-center gap-2">
              <div className="flex items-center gap-3">
                <Loader2 className="w-5 h-5 animate-spin text-blue-500" />
                <div className="text-sm font-medium">Loading latest backtest results...</div>
              </div>
              {rehydratingInfo && (
                <div className="text-xs text-muted-foreground">{rehydratingInfo}</div>
              )}
            </div>
          </div>
        )}
        <CardContent className="py-4">
          {/* Load Prior Backtest */}
          {recentRuns.length > 0 && (
            <div className="flex items-center gap-2 mb-3">
              <label className="text-sm text-muted-foreground shrink-0">Load Prior Backtest:</label>
              <Select
                value={selectedPriorRunId}
                onChange={(e) => setSelectedPriorRunId(e.target.value)}
                disabled={loading || isRehydrating}
                className="h-10 py-1 text-sm w-auto min-w-[360px]"
              >
                <option value="">Select a run...</option>
                {recentRuns.map((run) => {
                  const dateRange = run.date_range_start === run.date_range_end
                    ? run.date_range_start
                    : `${run.date_range_start} \u2192 ${run.date_range_end}`
                  const pts = run.summary?.total_points
                  const ptsLabel = pts != null ? `${pts >= 0 ? '+' : ''}${Number(pts).toFixed(1)}pts` : ''
                  const alerts = getEnabledAlertTypes(run.config_snapshot)
                  const alertsLabel = alerts.length > 0 ? alerts.join('/') : ''
                  const idShort = run.id.slice(0, 8)
                  const parts = [idShort, dateRange, ptsLabel, alertsLabel].filter(Boolean)
                  return (
                    <option key={run.id} value={run.id}>
                      {parts.join(' \u2014 ')}
                    </option>
                  )
                })}
              </Select>
              <Button
                onClick={handleLoadPriorRun}
                disabled={!selectedPriorRunId || loading || isRehydrating}
                className="bg-green-600 hover:bg-green-700 text-white px-4"
              >
                <ArrowRight className="w-3.5 h-3.5 mr-1" />
                Load
              </Button>
            </div>
          )}

          <div className="flex items-end gap-4 flex-wrap">
            {/* Start Date */}
            <div className="flex items-center gap-2">
              <label className="text-sm text-muted-foreground">Start:</label>
              <input
                type="date"
                value={startDate}
                onChange={(e) => {
                  const newStart = e.target.value
                  if (endDate && newStart > endDate) {
                    store.setDateRange(newStart, newStart)
                  } else {
                    store.setDateRange(newStart, endDate)
                  }
                  setDatesChangedByUser(true)
                }}
                min={getTwoYearsAgo()}
                max={getToday()}
                disabled={loading || isRehydrating}
                className="p-2 border rounded bg-background text-sm"
                style={{ colorScheme: 'dark' }}
              />
            </div>
            {/* End Date */}
            <div className="flex items-center gap-2">
              <label className="text-sm text-muted-foreground">End:</label>
              <input
                type="date"
                value={endDate}
                onChange={(e) => {
                  const newEnd = e.target.value
                  if (startDate && newEnd < startDate) {
                    store.setDateRange(newEnd, newEnd)
                  } else {
                    store.setDateRange(startDate, newEnd)
                  }
                  setDatesChangedByUser(true)
                }}
                min={getTwoYearsAgo()}
                max={getToday()}
                disabled={loading || isRehydrating}
                className="p-2 border rounded bg-background text-sm"
                style={{ colorScheme: 'dark' }}
              />
            </div>
            {/* Days selected + Set */}
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground">
                {startDate && endDate && startDate !== endDate
                  ? `${Math.ceil((new Date(endDate).getTime() - new Date(startDate).getTime()) / (1000 * 60 * 60 * 24)) + 1} days`
                  : '\u00A0'}
              </span>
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

            {/* Separator */}
            <div className="h-8 w-px bg-border" />

            {/* Trading Profile */}
            <div className="flex items-center gap-2">
              <label className="text-xs text-muted-foreground shrink-0">Profile</label>
              <Select
                value={selectedProfile}
                onChange={(e) => store.setSelectedProfile(e.target.value)}
                disabled={loading || isRehydrating}
                className="h-9 py-1 text-sm"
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
                className="flex items-center gap-1 h-9 text-xs shrink-0"
              >
                <Settings className="w-3 h-3" />
                Manage
              </Button>
            </div>

            {/* Separator */}
            <div className="h-8 w-px bg-border" />

            {/* Run Button */}
            <Button
              onClick={runBacktest}
              disabled={loading || isRehydrating || !selectedProfile || !startDate || !endDate}
              className="bg-green-600 hover:bg-green-700 px-6"
            >
              {loading ? 'Running...' : (
                <span className="flex items-center gap-2">
                  <PlayCircle className="w-4 h-4" />
                  Run Backtest
                </span>
              )}
            </Button>
          </div>
          {error && (
            <div className="mt-3 p-3 bg-red-500/10 border border-red-500/30 rounded text-red-600 text-sm">
              {error}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Results */}
      <div>
          {/* Results Tabs with Recheck button */}
          <div className="flex items-center mb-4">
            <Tabs>
              <TabsList>
                <TabsTrigger
                  active={resultsTab === 'datacheck'}
                  onClick={() => store.setResultsTab('datacheck')}
                >
                  <Database className="w-3.5 h-3.5 mr-1" />
                  Available Data
                </TabsTrigger>
                <TabsTrigger
                  active={resultsTab === 'latest'}
                  onClick={() => store.setResultsTab('latest')}
                >
                  <BarChart3 className="w-3.5 h-3.5 mr-1" />
                  Backtest Results
                </TabsTrigger>
                <TabsTrigger
                  active={resultsTab === 'profile'}
                  onClick={() => store.setResultsTab('profile')}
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
                onChange={(e) => store.setSelectedProfile(e.target.value)}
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
                For backtest run on {new Date(currentRunCompletedAt).toLocaleString()}
                {currentRunId && (
                  <span
                    className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-purple-500/10 text-purple-400 border border-purple-500/20 cursor-pointer hover:text-purple-300 transition-colors"
                    onClick={() => navigator.clipboard.writeText(currentRunId)}
                    title={`Copy run ID: ${currentRunId}`}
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
                      <div className="flex items-center justify-center gap-3 mb-2">
                        <Loader2 className="w-5 h-5 animate-spin text-blue-500" />
                        <div className="text-lg font-semibold">Running backtest...</div>
                      </div>
                      <div className="text-sm text-muted-foreground mb-1">
                        {startDate === endDate ? startDate : `${startDate} to ${endDate}`}
                      </div>
                      <div className="text-sm text-muted-foreground mb-4">
                        Processing trade alerts and calculating results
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

                  {/* Context Data Quality */}
                  {result.context_data && result.context_data.length > 0 && (() => {
                    const allOk = result.context_data!.every(d => d.overall_status === 'ok')
                    const issueCount = result.context_data!.filter(d => d.overall_status !== 'ok').length
                    const borderColor = allOk ? 'border-green-500/30 bg-green-500/5' : 'border-yellow-500/30 bg-yellow-500/5'
                    const textColor = allOk ? 'text-green-500' : 'text-yellow-500'
                    const isSingleDay = result.context_data!.length === 1

                    return (
                      <details className={`p-4 rounded-lg border ${borderColor}`}>
                        <summary className={`cursor-pointer text-sm font-medium ${textColor}`}>
                          {!allOk && <AlertTriangle className="h-4 w-4 inline-block align-text-bottom mr-1.5" />}
                          {allOk ? 'Context data: all ok' : `Context data: ${issueCount} day${issueCount !== 1 ? 's' : ''} with issues`}
                        </summary>
                        <div className="mt-3 space-y-4 text-xs">
                          {result.context_data!.map((day, di) => (
                            <div key={di}>
                              {!isSingleDay && (
                                <div className="font-bold text-muted-foreground mb-2">{day.date}</div>
                              )}

                              {/* Levels - 3-column grid */}
                              <div className="mb-0.5">
                                <div className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground mb-0.5">Levels</div>
                                <div className="grid grid-cols-3 gap-x-4 gap-y-0.5">
                                  {Object.entries(day.levels).flatMap(([source, check]) => {
                                    const items: { name: string; displayName: string; source: string; present: boolean }[] = []
                                    for (const name of check.expected ?? []) {
                                      items.push({
                                        name,
                                        displayName: LEVEL_DISPLAY_NAMES[name] ?? name,
                                        source,
                                        present: !(check.missing?.includes(name)),
                                      })
                                    }
                                    for (const name of check.auto_calculated ?? []) {
                                      items.push({
                                        name,
                                        displayName: LEVEL_DISPLAY_NAMES[name] ?? name,
                                        source: 'auto-calculated',
                                        present: true,
                                      })
                                    }
                                    return items
                                  }).map(item => (
                                    <div key={item.name} className="flex items-center justify-between gap-2 text-xs">
                                      <div className="flex items-center gap-1.5 min-w-0">
                                        <StatusDot status={item.present ? 'ok' : 'error'} />
                                        <span className={`truncate ${item.present ? 'text-muted-foreground' : 'text-destructive'}`}>{item.displayName}</span>
                                      </div>
                                      <span className="text-muted-foreground/50 text-[10px] shrink-0">{item.source}</span>
                                    </div>
                                  ))}
                                </div>
                              </div>

                              {/* Conditions & Zones - 3-col grid to match levels */}
                              <div className="grid grid-cols-3 gap-x-4 text-xs">
                                <div className="flex items-center justify-between gap-2">
                                  <div className="flex items-center gap-1.5">
                                    <StatusDot status={day.conditions.status} />
                                    <span className="text-muted-foreground">Conditions</span>
                                  </div>
                                  <span className="text-muted-foreground/50 text-[10px]">COND</span>
                                </div>
                                <div className="flex items-center justify-between gap-2">
                                  <div className="flex items-center gap-1.5">
                                    <StatusDot status={day.zones.status} />
                                    <span className="text-muted-foreground">Zones</span>
                                  </div>
                                  <span className="text-muted-foreground/50 text-[10px]">{day.zones.count ?? 0} nearby / {day.zones.total ?? 0} total</span>
                                </div>
                              </div>
                            </div>
                          ))}
                        </div>
                      </details>
                    )
                  })()}

                  {/* Stats Grid */}
                  <StatsGrid
                    totalTrades={displayedStats.trades + displayedStats.openCount}
                    wins={displayedStats.wins}
                    losses={displayedStats.losses}
                    totalPoints={displayedStats.points}
                    totalPnl={displayedStats.pnl}
                    winRate={displayedStats.winRate}
                    maxProfit={displayedStats.maxProfit}
                    maxProfitPoints={displayedStats.maxProfitPoints}
                    maxDrawdown={displayedStats.maxDrawdown}
                    maxDrawdownPoints={displayedStats.maxDrawdownPoints}
                    openCount={displayedStats.openCount}
                    circuitBreaker={displayedStats.circuitBreaker}
                    days={selectedDay === 'all' ? result.daily_results?.length : undefined}
                  />

                  {/* Alert Types + Exit Breakdown */}
                  <TradeBreakdownCard
                    alertTypeCounts={displayedStats.sourceBreakdown}
                    exitBreakdown={displayedStats.exitBreakdown}
                    disqualBreakdown={displayedStats.disqualBreakdown}
                  />

                  {/* Source Performance + Time of Day */}
                  {Object.keys(displayedStats.sourcePerformance).length > 0 && (
                    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                      <SourcePerformanceCard
                        data={displayedStats.sourcePerformance}
                        onSourceSelect={setSelectedSource}
                        selectedSource={selectedSource}
                      />
                      <TimeOfDayCard
                        data={filteredTimeOfDay ?? displayedStats.timeOfDayAnalysis}
                        filterLabel={selectedSource}
                      />
                    </div>
                  )}

                  {/* Daily Results Table */}
                  {result.date_range && result.daily_results && result.daily_results.length > 0 ? (() => {
                    const toggleSort = (field: DaySortField) => {
                      if (daySortField === field) {
                        setDaySortAsc(!daySortAsc)
                      } else {
                        setDaySortField(field)
                        setDaySortAsc(field === 'date')
                      }
                    }

                    const SortHeader = ({ field, children }: { field: DaySortField; children: React.ReactNode }) => (
                      <th
                        className="p-2 text-left cursor-pointer hover:text-foreground select-none"
                        onClick={() => toggleSort(field)}
                      >
                        <span className="inline-flex items-center gap-1">
                          {children}
                          {daySortField === field && (
                            <ArrowUpDown className="w-3 h-3 text-blue-400" />
                          )}
                        </span>
                      </th>
                    )

                    const sortedDays = [...result.daily_results].sort((a, b) => {
                      const eqA = result.equity_metrics?.[a.date]
                      const eqB = result.equity_metrics?.[b.date]
                      let cmp = 0
                      switch (daySortField) {
                        case 'date': cmp = a.date.localeCompare(b.date); break
                        case 'trades': cmp = a.trades - b.trades; break
                        case 'disqual': cmp = (a.disqual_count ?? 0) - (b.disqual_count ?? 0); break
                        case 'maxOpen': cmp = (a.max_open ?? 0) - (b.max_open ?? 0); break
                        case 'wins': cmp = a.wins - b.wins; break
                        case 'winRate': cmp = (a.win_rate ?? 0) - (b.win_rate ?? 0); break
                        case 'points': cmp = (a.points || 0) - (b.points || 0); break
                        case 'pnl': cmp = a.pnl_dollars - b.pnl_dollars; break
                        case 'peak': cmp = (eqA?.max_profit ?? 0) - (eqB?.max_profit ?? 0); break
                        case 'drawdown': cmp = (eqA?.max_drawdown ?? 0) - (eqB?.max_drawdown ?? 0); break
                      }
                      return daySortAsc ? cmp : -cmp
                    })

                    const hasEquity = result.daily_results.some(d => result.equity_metrics?.[d.date])

                    // Build coverage lookup by date for warning indicators
                    const coverageByDate: Record<string, number> = {}
                    if (result.price_coverage) {
                      for (const cov of result.price_coverage) {
                        coverageByDate[cov.date] = cov.coverage_pct
                      }
                    }

                    // Build context data lookup by date for warning indicators
                    const contextByDate: Record<string, ContextDataDay> = {}
                    if (result.context_data) {
                      for (const cd of result.context_data) {
                        contextByDate[cd.date] = cd
                      }
                    }

                    return (
                      <Card>
                        <CardHeader className="pb-2">
                          <div className="flex items-center justify-between">
                            <CardTitle className="text-sm font-medium">Daily Results ({result.daily_results.length} days)</CardTitle>
                            <div className="flex items-center gap-2">
                              {result.run_id && (
                                <Button
                                  variant="outline"
                                  size="sm"
                                  className="h-7 text-xs border-blue-500/50 text-blue-400 hover:bg-blue-500/10"
                                  onClick={() => handleExport(result.run_id!)}
                                >
                                  <Download className="w-3.5 h-3.5 mr-1" /> Excel Export
                                </Button>
                              )}
                              <Button
                                variant={selectedDay === 'all' ? 'default' : 'outline'}
                                size="sm"
                                className="h-7 text-xs"
                                onClick={() => store.setSelectedDay('all')}
                              >
                                All Days
                              </Button>
                            </div>
                          </div>
                        </CardHeader>
                        <CardContent className="pt-0">
                          <div className="rounded border overflow-auto">
                            <table className="w-full text-sm">
                              <thead className="bg-muted/50 text-muted-foreground text-xs">
                                <tr>
                                  <SortHeader field="date">Date</SortHeader>
                                  <SortHeader field="trades">Trades</SortHeader>
                                  <SortHeader field="disqual">Disqual</SortHeader>
                                  <SortHeader field="maxOpen">Max Open</SortHeader>
                                  <SortHeader field="wins">W/L/BE</SortHeader>
                                  <SortHeader field="winRate">Win %</SortHeader>
                                  <SortHeader field="points">Points</SortHeader>
                                  <SortHeader field="pnl">P&L</SortHeader>
                                  {hasEquity && <SortHeader field="peak">Peak P&L</SortHeader>}
                                  {hasEquity && <SortHeader field="drawdown">Max Drawdown</SortHeader>}
                                  <th className="p-2 w-10"></th>
                                </tr>
                              </thead>
                              <tbody>
                                {sortedDays.map((day) => {
                                  const dayEquity = result.equity_metrics?.[day.date]
                                  const pnl = day.pnl_dollars
                                  const be = day.trades - day.wins - day.losses
                                  const isSelected = selectedDay === day.date
                                  const hasCB = dayEquity?.circuit_breaker?.triggered

                                  return (
                                    <tr
                                      key={day.date}
                                      className={`border-t cursor-pointer hover:bg-muted/30 transition-colors ${isSelected ? 'bg-blue-500/10' : ''}`}
                                      onClick={() => store.setSelectedDay(isSelected ? 'all' : day.date)}
                                    >
                                      <td className="p-2 font-medium">
                                        <span className="inline-flex items-center gap-1">
                                          {day.date}
                                          {coverageByDate[day.date] !== undefined && coverageByDate[day.date] < 97 && (
                                            <span title={`Price coverage: ${coverageByDate[day.date].toFixed(1)}% — data gaps may affect results`}>
                                              <AlertTriangle
                                                className="w-3.5 h-3.5 text-yellow-500"
                                              />
                                            </span>
                                          )}
                                          {contextByDate[day.date] && contextByDate[day.date].overall_status !== 'ok' && (
                                            <span title={`Context data: ${contextByDate[day.date].overall_status} — some qualification data may be missing`}>
                                              <Database
                                                className={`w-3.5 h-3.5 ${contextByDate[day.date].overall_status === 'error' ? 'text-red-500' : 'text-yellow-500'}`}
                                              />
                                            </span>
                                          )}
                                          {hasCB && (
                                            <span
                                              className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold bg-red-500/20 text-red-400"
                                              title={`Circuit breaker fired at ${new Date(dayEquity!.circuit_breaker!.triggered_at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })} — closed ${dayEquity!.circuit_breaker!.trades_closed} trades, P&L: $${dayEquity!.circuit_breaker!.daily_pnl_at_trigger}`}
                                            >
                                              CB
                                            </span>
                                          )}
                                        </span>
                                      </td>
                                      <td className="p-2">{day.trades}</td>
                                      <td className="p-2 text-muted-foreground">{day.disqual_count ?? 0}</td>
                                      <td className="p-2">{day.max_open ?? '—'}</td>
                                      <td className="p-2">
                                        <span className="text-green-500">{day.wins}</span>
                                        {' / '}
                                        <span className="text-red-500">{day.losses}</span>
                                        {' / '}
                                        <span className="text-blue-500">{be}</span>
                                      </td>
                                      <td className={`p-2 ${(day.win_rate ?? 0) >= 70 ? 'text-green-500' : (day.win_rate ?? 0) >= 50 ? 'text-yellow-500' : 'text-red-500'}`}>
                                        {(day.win_rate ?? 0).toFixed(0)}%
                                      </td>
                                      <td className={`p-2 font-medium ${(day.points || 0) >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                                        {(day.points || 0) >= 0 ? '+' : ''}{(day.points || 0).toFixed(1)}
                                      </td>
                                      <td className={`p-2 font-bold ${pnl >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                                        {pnl >= 0 ? '+' : ''}${pnl.toFixed(0)}
                                      </td>
                                      {hasEquity && (
                                        <td className="p-2 text-green-500">
                                          {dayEquity && dayEquity.max_profit > 0
                                            ? `+${dayEquity.max_profit_points != null ? dayEquity.max_profit_points.toFixed(1) : '?'} / +$${dayEquity.max_profit.toFixed(0)}`
                                            : '—'}
                                        </td>
                                      )}
                                      {hasEquity && (
                                        <td className="p-2 text-red-500">
                                          {dayEquity && dayEquity.max_drawdown < 0
                                            ? `${dayEquity.max_drawdown_points != null ? dayEquity.max_drawdown_points.toFixed(1) : '?'} / $${dayEquity.max_drawdown.toFixed(0)}`
                                            : '—'}
                                        </td>
                                      )}
                                      <td className="p-2">
                                        <Button
                                          variant="ghost"
                                          size="sm"
                                          className="h-6 w-6 p-0"
                                          onClick={(e) => {
                                            e.stopPropagation()
                                            enterHistoricalMode(day.date, selectedProfile, day.pnl_dollars)
                                            setActiveTab('dashboard')
                                          }}
                                          title="Go to Dashboard"
                                        >
                                          <ArrowRight className="w-3.5 h-3.5" />
                                        </Button>
                                      </td>
                                    </tr>
                                  )
                                })}
                              </tbody>
                            </table>
                          </div>
                        </CardContent>
                      </Card>
                    )
                  })() : (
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
                          // For levels with source indicators (KDL, POC, MA), format as "Levels (KDL)"
                          const levelSources = ['KDL', 'POC', 'MA']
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
  )
}
