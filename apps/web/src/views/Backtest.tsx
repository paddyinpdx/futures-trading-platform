// dprint-ignore-file
// TODO: Fix dprint instability - complex nested ternaries in JSX className attributes
// cause "formatting not stable" errors. Filed issue: https://github.com/dprint/dprint-plugin-typescript/issues/XXX
import React, { useState, useEffect, useCallback, useRef } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { PlayCircle, Database, ArrowRight, RefreshCw, FileJson, BarChart3, Loader2, Plus, X, GitCompareArrows } from 'lucide-react'
import { api } from '@/api/client'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { useBacktestStore } from '@/stores/useBacktestStore'
import { BacktestRunPanel } from '@/components/backtest/BacktestRunPanel'
import { ComparePanel } from '@/components/backtest/ComparePanel'
import { EmatagPrimeStaleModal } from '@/components/backtest/EmatagPrimeStaleModal'
import type { TradingProfile, DataAvailabilityResponse, BacktestRun, BacktestRequest } from '@/api/types'
import type { BacktestResult, BacktestSummary, CircuitBreakerInfo, EmatagPrimeStale, RunSlot } from '@/types/backtest'
import { EmatagPrimeStaleError } from '@/types/backtest'
import { RthDateLabel } from '@/components/common/RthDateLabel'
import {
  addDays,
  getTradingDate,
  snapBackwardToWeekday,
  snapForwardToWeekday,
} from '@/utils/tradingDate'

const getTwoYearsAgo = () => {
  const d = new Date()
  d.setFullYear(d.getFullYear() - 2)
  const year = d.getFullYear()
  const month = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

const getMaxBacktestDate = getTradingDate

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
    max_drawdown: summary.max_drawdown ?? null,
    max_drawdown_points: summary.max_drawdown_points ?? null,
    circuit_breaker_count: summary.circuit_breaker_count,
    circuit_breaker_days: summary.circuit_breaker_days,
    alerts_processed: 0,
    exit_breakdown: summary.exit_breakdown,
    source_breakdown: summary.source_breakdown,
    qualification_breakdown: summary.qualification_breakdown,
    fvgrev_entry_breakdown: summary.fvgrev_entry_breakdown,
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
      max_drawdown: d.max_drawdown ?? null,
      max_drawdown_points: d.max_drawdown_points ?? null,
      circuit_breaker: d.circuit_breaker,
    })) as BacktestResult['daily_results'],
    date_range: run.date_range_start !== run.date_range_end ? {
      start: run.date_range_start,
      end: run.date_range_end,
      days: summary.daily_results?.length ?? 0
    } : undefined,
    anomaly_total: summary.anomaly_total,
    anomaly_counts: summary.anomaly_counts,
  }

  if (run.data_availability?.price_coverage) {
    results.price_coverage = run.data_availability.price_coverage
  }
  if (run.data_availability?.context_data) {
    results.context_data = run.data_availability.context_data
  }
  return results
}

const ALERT_TYPE_ORDER = ['fvgrev', 'bbrev']

/** Extract enabled alert type acronyms from a run's config_snapshot. */
function getEnabledAlertTypes(configSnapshot: Record<string, unknown>): string[] {
  const qual = configSnapshot?.qualification as Record<string, unknown> | undefined
  const alertTypes = qual?.alert_types as Record<string, { enabled?: boolean }> | undefined
  if (!alertTypes) return []
  return ALERT_TYPE_ORDER.filter(key => alertTypes[key]?.enabled).map(k => {
    if (k === 'bbrev') {
      const src = (alertTypes[k] as Record<string, unknown>)?.source
      return typeof src === 'string' ? src : 'BBREV'
    }
    return k.toUpperCase()
  })
}

/**
 * Convert a nested override object back to dot-notation text for the textarea.
 * E.g., { management: { exit_settings: { stop_loss: { initial: 3.0 } } } }
 * becomes "management.exit_settings.stop_loss.initial: 3.0"
 */
function overrideToText(override: Record<string, unknown>): string {
  const lines: string[] = []
  const walk = (obj: Record<string, unknown>, path: string) => {
    for (const [key, val] of Object.entries(obj)) {
      const fullPath = path ? `${path}.${key}` : key
      if (val && typeof val === 'object' && !Array.isArray(val)) {
        walk(val as Record<string, unknown>, fullPath)
      } else {
        lines.push(`${fullPath}: ${val}`)
      }
    }
  }
  walk(override, '')
  return lines.join('\n')
}


/**
 * Parse dot-notation override text into a nested settings override object.
 * Supports short keys (auto-resolved against profile settings) and full dotted paths.
 */
function parseOverrideText(
  text: string,
  profileSettings: Record<string, unknown> | null,
): { override: Record<string, unknown>; error: string | null } {
  if (!text.trim()) return { override: {}, error: null }

  const lines = text.split('\n').filter(l => l.trim() && !l.trim().startsWith('#'))
  const result: Record<string, unknown> = {}

  // Build a lookup of all paths in the profile settings
  const allPaths: Map<string, string> = new Map() // leafKey -> fullPath
  const ambiguousKeys: Set<string> = new Set()
  if (profileSettings) {
    const walk = (obj: Record<string, unknown>, path: string) => {
      for (const [key, val] of Object.entries(obj)) {
        const fullPath = path ? `${path}.${key}` : key
        if (val && typeof val === 'object' && !Array.isArray(val)) {
          walk(val as Record<string, unknown>, fullPath)
        } else {
          if (allPaths.has(key)) {
            ambiguousKeys.add(key)
          }
          allPaths.set(key, fullPath)
        }
      }
    }
    walk(profileSettings, '')
  }

  for (const line of lines) {
    const colonIdx = line.indexOf(':')
    if (colonIdx === -1) {
      return { override: {}, error: `Missing ':' in line: ${line.trim()}` }
    }
    const rawKey = line.slice(0, colonIdx).trim()
    const rawVal = line.slice(colonIdx + 1).trim()

    if (!rawKey) {
      return { override: {}, error: `Empty key in line: ${line.trim()}` }
    }

    // Auto-type the value
    let parsedVal: unknown
    if (rawVal === 'true') parsedVal = true
    else if (rawVal === 'false') parsedVal = false
    else if (rawVal === 'null') parsedVal = null
    else if (/^-?\d+(\.\d+)?$/.test(rawVal)) parsedVal = parseFloat(rawVal)
    else if (rawVal.startsWith('[') || rawVal.startsWith('{')) {
      try {
        parsedVal = JSON.parse(rawVal)
      } catch {
        return { override: {}, error: `Invalid JSON in line: ${line.trim()}` }
      }
    }
    else parsedVal = rawVal

    // Resolve key path
    let fullPath: string
    if (rawKey.includes('.')) {
      // Full dotted path — use as-is
      fullPath = rawKey
    } else if (ambiguousKeys.has(rawKey)) {
      return { override: {}, error: `Ambiguous key "${rawKey}" — use full dotted path` }
    } else if (allPaths.has(rawKey)) {
      fullPath = allPaths.get(rawKey)!
    } else {
      return { override: {}, error: `Unknown key "${rawKey}"` }
    }

    // Set nested value
    const parts = fullPath.split('.')
    let current: Record<string, unknown> = result
    for (let i = 0; i < parts.length - 1; i++) {
      if (!(parts[i] in current) || typeof current[parts[i]] !== 'object') {
        current[parts[i]] = {}
      }
      current = current[parts[i]] as Record<string, unknown>
    }
    current[parts[parts.length - 1]] = parsedVal
  }

  return { override: result, error: null }
}

const BACKTEST_SELECTED_PROFILE_KEY = 'backtest-selected-profile'

const LEGACY_KEYS = [
  'keryx_backtest_run_id',
  'keryx_backtest_selected_profile_tab',
  'keryx_backtest_state',
  'backtest-run-id',
]

export function Backtest() {
  const { setActiveTab, enterHistoricalMode } = useSystemStore()

  const store = useBacktestStore()
  const {
    runs, startDate, endDate, selectedProfile, alertOrigin, resultsTab,
    selectedDay, configSnapshot, recentRuns, disallowGatedTradeAlerts,
  } = store

  const currentRunId = runs[0]?.runId ?? null
  const result = runs[0]?.result ?? null

  useEffect(() => {
    LEGACY_KEYS.forEach(key => localStorage.removeItem(key))
  }, [])

  const [isRehydrating, setIsRehydrating] = useState(!result)
  const [rehydratingInfo] = useState<string | null>(null)

  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string>('')
  const abortControllersRef = React.useRef<AbortController[]>([])
  const [, setDatesChangedByUser] = useState(false)

  const [selectedPriorRunId, setSelectedPriorRunId] = useState<string>('')
  const runIdInputRef = useRef<HTMLInputElement>(null)

  const [configSnapshotLoading, setConfigSnapshotLoading] = useState(false)

  const [profiles, setProfiles] = useState<TradingProfile[]>([])

  const [availabilityResult, setAvailabilityResult] = useState<DataAvailabilityResponse | null>(null)
  const [availabilityLoading, setAvailabilityLoading] = useState(false)
  const [availabilityCheckedAt, setAvailabilityCheckedAt] = useState<string | null>(null)
  // EMATAG prime guard: when POST /backtest 409s, this holds the payload and opens
  // the read-only modal. See plans/ematag-backtest-prime-guard.md.
  const [primeStale, setPrimeStale] = useState<EmatagPrimeStale | null>(null)

  const variationErrors = runs.slice(1).map(slot => {
    if (!slot.overrideText.trim()) return null
    const slotProfileSettings = profiles.find(p => p.name === slot.profileName)?.settings ?? null
    const { error: parseError } = parseOverrideText(slot.overrideText, slotProfileSettings as Record<string, unknown> | null)
    return parseError
  })

  // Find the most recent trading day by checking market status
  const getMostRecentTradingDay = useCallback(async (ticker: string): Promise<string> => {
    let dateStr = getTradingDate()
    for (let i = 0; i < 10; i++) {
      try {
        const status = await api.isDateTradingDay(dateStr, ticker)
        if (status.is_trading_day) {
          return dateStr
        }
      } catch (err) {
        console.error(`Failed to check market status for ${dateStr}:`, err)
      }
      dateStr = snapBackwardToWeekday(addDays(dateStr, -1))
    }

    return getMaxBacktestDate()
  }, [])

  // Initialize page on mount - use cached store data or fetch from API
  useEffect(() => {
    const initialize = async () => {
      // If store has cached results, just refresh profiles + dropdown
      if (result && currentRunId) {
        const [profilesData] = await Promise.all([
          api.getTradingProfiles(),
          // Always refresh recent runs (component unmounts on tab switch, so dropdown goes stale)
          api.getBacktestRuns(20, 0, 'completed', true)
            .then(res => store.setRecentRuns(res.runs))
            .catch(() => {}),
        ])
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
        // Pre-fill form from latest run metadata (lightweight, no full fetch)
        store.setDateRange(latestRunMeta.date_range_start, latestRunMeta.date_range_end)
        if (latestRunMeta.profile_name) {
          store.setSelectedProfile(latestRunMeta.profile_name)
        }
        setIsRehydrating(false)
        return
      }

      // No completed runs found - set defaults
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
  const [anomalyCount, setAnomalyCount] = useState(0)
  const handleExport = useCallback(async (runId: string) => {
    try {
      const { blob, filename, anomalyCount: count } = await api.exportBacktest(runId)
      setAnomalyCount(count)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } catch (err) {
      console.error('Export failed:', err)
    }
  }, [])

  // Handle loading a prior run from the dropdown
  const handleLoadPriorRun = useCallback(async (runIdOverride?: string) => {
    const targetId = runIdOverride || selectedPriorRunId
    if (!targetId) return
    let runMeta = recentRuns.find(r => r.id === targetId)

    // Not in recentRuns — fetch from API (supports full UUID or short prefix)
    if (!runMeta) {
      try {
        const fetched = await api.getBacktestRun(targetId, true)
        runMeta = fetched as BacktestRun
        // Update selectedPriorRunId with resolved full ID
        setSelectedPriorRunId(runMeta.id)
      } catch {
        console.error('Failed to load run by ID:', targetId)
        return
      }
    }

    setIsRehydrating(true)
    store.setDateRange(runMeta.date_range_start, runMeta.date_range_end)
    store.setSelectedDay('all')
    if (runMeta.profile_name) {
      store.setSelectedProfile(runMeta.profile_name)
    }

    // Check if this is a grouped run
    if (runMeta.group_id) {
      try {
        // Fetch all runs in the group (need full config_snapshot for override labels)
        const groupResponse = await api.getBacktestRuns(10, 0, 'completed', false, runMeta.group_id)
        const groupRuns = groupResponse.runs

        // Build RunSlot[] from group runs
        const slots: RunSlot[] = groupRuns.map((gr, i) => {
          let res: BacktestResult | null = null
          if (gr.summary) {
            res = buildResultFromSummary(gr, gr.summary)
          }
          const overrideInfo = gr.config_snapshot?.['_settings_override'] as Record<string, unknown> | undefined
          return {
            label: i === 0 ? 'Base' : `v${i}`,
            profileName: gr.profile_name || '',
            settingsOverride: overrideInfo || {},
            overrideText: overrideInfo ? overrideToText(overrideInfo) : '',
            result: res,
            runId: gr.id,
            completedAt: gr.completed_at || null,
            status: 'done' as const,
            error: null,
          }
        })

        store.setRuns(slots)
        store.setConfigSnapshot(groupRuns[0]?.config_snapshot ?? null)
      } catch (err) {
        console.error('Failed to load group runs:', err)
      }
    } else {
      // Single run — fetch lightweight (summary + config, no heavy JSONB)
      try {
        const run = await api.getBacktestRun(runMeta.id, true)
        store.setConfigSnapshot(run.config_snapshot ?? null)
        if (run.summary) {
          const results = buildResultFromSummary(run, run.summary)
          store.setResult(results, run.id, run.completed_at || null)
        } else {
          store.setResult(null, run.id, run.completed_at || null)
        }
      } catch (err) {
        console.error('Failed to load run:', err)
        store.setResult(null, runMeta.id, runMeta.completed_at || null)
      }
    }

    store.setResultsTab('run-0')
    setIsRehydrating(false)

    // Lazy-load heavy fields (data_availability) in background
    // Only needed for single runs (group runs already fetched full data above)
    if (!runMeta.group_id) {
      api.getBacktestRunDetails(runMeta.id).then((details) => {
        const { runs } = useBacktestStore.getState()
        if (!runs[0]?.result) return
        const updated = { ...runs[0].result }
        if (details.data_availability) {
          const da = details.data_availability as { price_coverage?: BacktestResult['price_coverage']; context_data?: BacktestResult['context_data'] }
          if (da.price_coverage) updated.price_coverage = da.price_coverage
          if (da.context_data) updated.context_data = da.context_data
        }
        store.setRunSlot(0, { result: updated })
      }).catch(() => { /* non-critical */ })
    }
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
        const run = await api.getBacktestRun(currentRunId, true)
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
    store.setResultsTab('datacheck')

    if (!startDate || !endDate) return
    if (!selectedProfile) return

    setAvailabilityLoading(true)
    setAvailabilityResult(null)

    try {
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

  const isSetButtonEnabled = (startDate !== lastCheckedStartDate || endDate !== lastCheckedEndDate) && !availabilityLoading

  /** Build a BacktestResult from the inline summary in the API response */
  const buildResultFromResponse = (data: {
    run_id?: string | null
    date_range_start?: string | null
    date_range_end?: string | null
    summary?: BacktestSummary | Record<string, unknown> | null
    price_coverage?: BacktestResult['price_coverage']
    context_data?: BacktestResult['context_data']
  }): BacktestResult => {
    const dateStart = data.date_range_start || startDate
    const dateEnd = data.date_range_end || endDate

    const s = (data.summary || {}) as BacktestSummary & { daily_results?: Array<Record<string, unknown>> }
    const dailyResults = (s.daily_results || []).map((d: Record<string, unknown>) => ({
      date: d.date as string,
      trades: (d.total_trades as number) || 0,
      wins: (d.wins as number) || 0,
      losses: (d.losses as number) || 0,
      pnl_dollars: (d.total_pnl_dollars as number) || 0,
      points: (d.total_points as number) || 0,
      win_rate: (d.win_rate as number) || 0,
      disqual_count: d.disqual_count as number | undefined,
      max_open: d.max_open as number | undefined,
      exit_breakdown: (d.exit_breakdown as Record<string, number>) || {},
      source_breakdown: (d.source_breakdown as Record<string, number>) || {},
      tag_analysis: (d.tag_analysis as BacktestResult['tag_analysis']) || {},
      source_performance: (d.source_performance as BacktestResult['source_performance']) || {},
      time_of_day_analysis: (d.time_of_day_analysis as BacktestResult['time_of_day_analysis']) || {},
      trade_summaries: (d.trade_summaries as Array<{ alert_source: string; opened_at: string; pnl_dollars: number; pnl_points: number }>) || [],
      max_drawdown: (d.max_drawdown as number) ?? null,
      max_drawdown_points: (d.max_drawdown_points as number) ?? null,
      circuit_breaker: d.circuit_breaker as CircuitBreakerInfo | undefined,
    }))

    const allTradeSummaries = dailyResults.flatMap((d) => d.trade_summaries || [])

    return {
      run_id: data.run_id || undefined,
      total_trades: (s.total_trades as number) || 0,
      wins: (s.wins as number) || 0,
      losses: (s.losses as number) || 0,
      win_rate: (s.win_rate as number) || 0,
      total_pnl_dollars: (s.total_pnl_dollars as number) || 0,
      total_points: (s.total_points as number) || 0,
      alerts_processed: 0,
      exit_breakdown: (s.exit_breakdown as Record<string, number>) || {},
      source_breakdown: (s.source_breakdown as Record<string, number>) || {},
      qualification_breakdown: s.qualification_breakdown,
      fvgrev_entry_breakdown: s.fvgrev_entry_breakdown,
      source_performance: (s.source_performance as BacktestResult['source_performance']) || {},
      time_of_day_analysis: (s.time_of_day_analysis as BacktestResult['time_of_day_analysis']) || {},
      tag_analysis: (s.tag_analysis as BacktestResult['tag_analysis']) || {},
      daily_results: dailyResults as BacktestResult['daily_results'],
      trade_summaries: allTradeSummaries,
      profit_factor: s.profit_factor as number | undefined,
      max_drawdown: (s.max_drawdown as number) ?? null,
      max_drawdown_points: (s.max_drawdown_points as number) ?? null,
      circuit_breaker_count: s.circuit_breaker_count as number | undefined,
      circuit_breaker_days: s.circuit_breaker_days as string[] | undefined,
      anomaly_total: s.anomaly_total,
      anomaly_counts: s.anomaly_counts,
      date_range: dateStart !== dateEnd ? {
        start: dateStart,
        end: dateEnd,
        days: dailyResults.length,
      } : undefined,
      price_coverage: data.price_coverage,
      context_data: data.context_data,
    }
  }

  const runAllBacktests = async (opts?: { forceStaleEmatag?: boolean }) => {
    const forceStaleEmatag = opts?.forceStaleEmatag === true
    if (!startDate || !endDate) {
      setError('Please select start and end dates')
      return
    }

    if (!selectedProfile) {
      setError('Please select a profile')
      return
    }

    // Check for variation parse errors
    const hasErrors = variationErrors.some(e => e !== null)
    if (hasErrors) {
      setError('Fix variation override errors before running')
      return
    }

    setLoading(true)
    setError('')
    store.setResultsTab('run-0')
    store.setSelectedDay('all')

    // Parse overrides for all variation slots (all use the base profile)
    const baseProfileSettings = profiles.find(p => p.name === selectedProfile)?.settings ?? null
    const resolvedRuns = runs.map((slot, i) => {
      if (i === 0) return { ...slot, settingsOverride: {} }
      const { override } = parseOverrideText(slot.overrideText, baseProfileSettings as Record<string, unknown> | null)
      return { ...slot, settingsOverride: override, label: `v${i}` }
    })

    // Update labels in store
    resolvedRuns.forEach((r, i) => {
      store.setRunSlot(i, { status: 'running', result: null, runId: null, completedAt: null, error: null, settingsOverride: r.settingsOverride, label: r.label })
    })

    // Generate group_id when multiple runs
    const groupId = runs.length > 1 ? crypto.randomUUID() : undefined

    // Create abort controllers
    const controllers = runs.map(() => new AbortController())
    abortControllersRef.current = controllers

    const isSingleDay = startDate === endDate

    // Fire all runs concurrently
    const promises = resolvedRuns.map(async (slot, i) => {
      const controller = controllers[i]
      try {
        // Inject the gated-alert toggle as a base management override; the
        // slot's own textarea override (slot.settingsOverride) wins on conflict
        // so a per-variation `management.disallow_gated_trade_alerts` still rules.
        const slotMgmt = (slot.settingsOverride.management as Record<string, unknown> | undefined) ?? {}
        const effectiveOverride: Record<string, unknown> = {
          ...slot.settingsOverride,
          management: {
            disallow_gated_trade_alerts: disallowGatedTradeAlerts,
            ...slotMgmt,
          },
        }
        const requestBody: BacktestRequest = {
          ...(isSingleDay ? { date: startDate } : { date_range: { start: startDate, end: endDate } }),
          profile_name: selectedProfile,
          settings_override: effectiveOverride,
          alert_origin: alertOrigin,
          group_id: groupId,
          ...(forceStaleEmatag ? { force_stale_ematag: true } : {}),
        }

        const data = await api.runBacktest(requestBody, controller.signal)

        if (data.error) {
          store.setRunSlot(i, { status: 'error', error: data.error })
          return
        }

        let results = buildResultFromResponse(data)

        // Fetch data availability via details endpoint
        if (data.run_id) {
          try {
            const details = await api.getBacktestRunDetails(data.run_id)
            if (details.data_availability) {
              const da = details.data_availability as { price_coverage?: BacktestResult['price_coverage']; context_data?: BacktestResult['context_data'] }
              if (da.price_coverage) results = { ...results, price_coverage: da.price_coverage }
              if (da.context_data) results = { ...results, context_data: da.context_data }
            }
          } catch {
            // Non-critical
          }
        }

        store.setRunSlot(i, {
          status: 'done',
          result: results,
          runId: data.run_id || null,
          completedAt: new Date().toISOString(),
          error: null,
        })
      } catch (err) {
        if (err instanceof Error && err.name === 'AbortError') {
          store.setRunSlot(i, { status: 'idle' })
          return
        }
        // EMATAG prime is stale/missing — surface the read-only guard modal and
        // leave the run un-launched (the slot returns to idle). The operator runs
        // /backfill-ematag, then Run again.
        if (err instanceof EmatagPrimeStaleError) {
          setPrimeStale(err.payload)
          store.setRunSlot(i, { status: 'idle' })
          return
        }
        store.setRunSlot(i, { status: 'error', error: err instanceof Error ? err.message : 'Failed' })
      }
    })

    await Promise.allSettled(promises)

    // Refresh recent runs list
    try {
      const runsResponse = await api.getBacktestRuns(20, 0, 'completed', true)
      store.setRecentRuns(runsResponse.runs)
    } catch {
      // Non-critical
    }

    // Enter historical mode with first slot's first day P&L
    const firstSlot = useBacktestStore.getState().runs[0]
    const firstResult = firstSlot?.result
    if (firstResult) {
      const dailyResults = firstResult.daily_results || []
      const firstDayPnL = dailyResults[0]?.pnl_dollars ?? 0
      enterHistoricalMode(startDate, selectedProfile, firstDayPnL)
    }

    // Auto-switch to Backtest view with the completed run ID
    const firstRunId = firstSlot?.runId
    if (firstRunId) {
      usePositionsStore.getState().setBacktestRunId(firstRunId)
      usePositionsStore.getState().setExcludeBacktest(false)
    }

    setLoading(false)
    abortControllersRef.current = []
  }

  const stopAllBacktests = async () => {
    // Abort all controllers
    for (const controller of abortControllersRef.current) {
      controller.abort()
    }
    abortControllersRef.current = []
    setLoading(false)

    // Cancel server-side
    try {
      const { runs: runningRuns } = await api.getBacktestRuns(10, 0, 'running')
      for (const run of runningRuns) {
        await api.cancelBacktestRun(run.id)
      }
    } catch {
      // Best-effort
    }
  }

  // Determine which run tabs to show
  const hasMultipleRuns = runs.length > 1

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
                <div className="text-sm font-medium">Loading backtest configuration...</div>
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
                onChange={(e) => {
                  setSelectedPriorRunId(e.target.value)
                  if (runIdInputRef.current) runIdInputRef.current.value = ''
                }}
                disabled={loading || isRehydrating}
                className="h-10 py-1 text-sm w-auto min-w-[360px]"
              >
                <option value="">Select a run...</option>
                {(() => {
                  // Group runs by group_id, collect solo runs, then merge chronologically
                  const grouped = new Map<string, { runs: BacktestRun[]; startedAt: string }>()
                  const entries: { key: string; startedAt: string; node: React.ReactNode }[] = []

                  for (const run of recentRuns) {
                    if (run.group_id) {
                      if (!grouped.has(run.group_id)) {
                        grouped.set(run.group_id, { runs: [], startedAt: run.started_at })
                      }
                      grouped.get(run.group_id)!.runs.push(run)
                    } else {
                      // Solo run — build option immediately
                      const dateRange = run.date_range_start === run.date_range_end
                        ? run.date_range_start
                        : `${run.date_range_start} \u2192 ${run.date_range_end}`
                      const pts = run.summary?.total_points
                      const ptsLabel = pts != null ? `${(pts as number) >= 0 ? '+' : ''}${Number(pts).toFixed(1)}pts` : ''
                      const alerts = getEnabledAlertTypes(run.config_snapshot)
                      const alertsLabel = alerts.length > 0 ? alerts.join('/') : ''
                      const idShort = run.id.slice(0, 8)
                      const parts = [idShort, run.ticker, dateRange, ptsLabel, alertsLabel].filter(Boolean)
                      entries.push({
                        key: run.id,
                        startedAt: run.started_at,
                        node: (
                          <option key={run.id} value={run.id}>
                            {parts.join(' \u2014 ')}
                          </option>
                        ),
                      })
                    }
                  }

                  // Build group entries
                  for (const [, group] of grouped) {
                    const groupRuns = group.runs
                    const representative = groupRuns[0]
                    const dateRange = representative.date_range_start === representative.date_range_end
                      ? representative.date_range_start
                      : `${representative.date_range_start} \u2192 ${representative.date_range_end}`
                    const points = groupRuns.map(r => {
                      const pts = r.summary?.total_points
                      return typeof pts === 'number' ? pts : null
                    }).filter((p): p is number => p !== null)
                    const bestPts = points.length > 0 ? Math.max(...points) : null
                    const ptsLabel = bestPts != null ? `${bestPts >= 0 ? '+' : ''}${bestPts.toFixed(1)}pts` : ''
                    const idShort = representative.id.slice(0, 8)
                    const parts = [`[${groupRuns.length} runs]`, idShort, representative.ticker, dateRange, ptsLabel].filter(Boolean)
                    entries.push({
                      key: representative.id,
                      startedAt: group.startedAt,
                      node: (
                        <option key={representative.id} value={representative.id}>
                          {parts.join(' \u2014 ')}
                        </option>
                      ),
                    })
                  }

                  // Sort all entries chronologically (most recent first)
                  entries.sort((a, b) => b.startedAt.localeCompare(a.startedAt))

                  return entries.map(e => e.node)
                })()}
              </Select>
              <span className="text-muted-foreground text-sm">or</span>
              <input
                ref={runIdInputRef}
                type="text"
                placeholder="Short Run ID"
                className="h-10 px-3 py-1 text-sm w-[140px] rounded-md border border-input bg-background"
                onChange={(e) => {
                  const input = e.target.value.trim()
                  setSelectedPriorRunId(input || '')
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    const input = e.currentTarget.value.trim()
                    if (input) {
                      handleLoadPriorRun(input)
                    }
                  }
                }}
                disabled={loading || isRehydrating}
              />
              <Button
                onClick={() => handleLoadPriorRun()}
                disabled={!selectedPriorRunId || loading || isRehydrating}
                className="bg-green-600 hover:bg-green-700 text-white px-4"
              >
                <ArrowRight className="w-3.5 h-3.5 mr-1" />
                Load
              </Button>
            </div>
          )}

          <div className="flex items-start gap-4 flex-wrap">
            {/* Start Date */}
            <div className="flex items-center gap-2">
              <RthDateLabel label="RTH Start" />
              <input
                type="date"
                value={startDate}
                onChange={(e) => {
                  const newStart = snapForwardToWeekday(e.target.value)
                  if (endDate && newStart > endDate) {
                    store.setDateRange(newStart, newStart)
                  } else {
                    store.setDateRange(newStart, endDate)
                  }
                  setDatesChangedByUser(true)
                }}
                min={getTwoYearsAgo()}
                max={getMaxBacktestDate()}
                disabled={loading || isRehydrating}
                className="p-2 border rounded bg-background text-sm"
                style={{ colorScheme: 'dark' }}
              />
            </div>
            {/* End Date */}
            <div className="flex items-center gap-2">
              <RthDateLabel label="RTH End" />
              <input
                type="date"
                value={endDate}
                onChange={(e) => {
                  const newEnd = snapBackwardToWeekday(e.target.value)
                  if (startDate && newEnd < startDate) {
                    store.setDateRange(newEnd, newEnd)
                  } else {
                    store.setDateRange(startDate, newEnd)
                  }
                  setDatesChangedByUser(true)
                }}
                min={getTwoYearsAgo()}
                max={getMaxBacktestDate()}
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

            {/* Alert source */}
            <div
              className="flex items-center gap-3 h-9"
              title="Which trade alerts to replay. CSV Backfill = historical TradingView CSV exports (default; full local history). Live = exactly what production received via webhook — ground-truth at turning points, but only where live alerts exist (prod has no backfill rows, so use Live for recent prod sessions)."
            >
              <span className="text-xs text-muted-foreground shrink-0">Alert Source</span>
              {([['backfill', 'CSV Backfill'], ['live', 'Live']] as const).map(([value, label]) => (
                <label key={value} className="flex items-center gap-1.5 text-sm cursor-pointer">
                  <input
                    type="radio"
                    name="alert-origin"
                    value={value}
                    checked={alertOrigin === value}
                    onChange={() => store.setAlertOrigin(value)}
                    disabled={loading || isRehydrating}
                    className="accent-blue-500"
                  />
                  {label}
                </label>
              ))}
            </div>

            {/* Separator */}
            <div className="h-8 w-px bg-border" />

            {/* Gated trade alerts */}
            <label
              className="flex items-center gap-1.5 text-sm cursor-pointer h-9"
              title="When on (default), trade alerts the indicator flagged as gated (metadata.gated — the on-chart yellow-triangle verdict) are skipped instead of opening trades, mirroring live where a gated alert requires operator approval. Turn off to open gated alerts and measure their quality (gated-vs-ungated A/B). JSON path: management.disallow_gated_trade_alerts"
            >
              <input
                type="checkbox"
                checked={disallowGatedTradeAlerts}
                onChange={(e) => store.setDisallowGatedTradeAlerts(e.target.checked)}
                disabled={loading || isRehydrating}
                className="accent-blue-500"
              />
              <span className="text-muted-foreground">Disallow opening trades from indicator-gated trade alerts</span>
            </label>

            {/* Separator */}
            <div className="h-8 w-px bg-border" />

            {/* Trading Profile + Variations */}
            <div className="flex flex-col gap-3">
              <div className="flex items-center gap-2">
                <label className="text-xs text-muted-foreground shrink-0">Profile</label>
                <Select
                  value={selectedProfile}
                  onChange={(e) => store.setSelectedProfile(e.target.value)}
                  disabled={loading || isRehydrating}
                  className="h-9 py-1 text-sm w-auto min-w-[140px] text-white"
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

                {/* Add Variation Button */}
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => store.addVariation()}
                  disabled={runs.length >= 4 || loading || isRehydrating}
                  className="flex items-center gap-1 h-9 text-xs shrink-0 border-blue-500/50 text-blue-400 hover:bg-blue-500/10"
                  title="Add a variation with different settings"
                >
                  <Plus className="w-3 h-3" />
                  Variation
                </Button>
              </div>

              {/* Variation rows — naturally left-aligned with Profile */}
              {runs.length > 1 && runs.slice(1).map((slot, idx) => {
                const variationIndex = idx + 1
                const parseError = variationErrors[idx]
                return (
                  <div key={variationIndex}>
                    <div className="flex items-start gap-2">
                      <label className="text-xs text-muted-foreground shrink-0 mt-2.5">v{variationIndex}</label>
                      <textarea
                        value={slot.overrideText}
                        onChange={(e) => store.setRunSlot(variationIndex, { overrideText: e.target.value })}
                        disabled={loading}
                        placeholder="stop_loss:&#10;  initial: 3.0"
                        rows={3}
                        className={`flex-1 min-w-[455px] font-mono text-xs p-2 border rounded bg-background resize-y placeholder:text-muted-foreground/30 placeholder:italic ${
                          parseError ? 'border-red-500' : 'border-border'
                        }`}
                      />
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => store.removeVariation(variationIndex)}
                        disabled={loading}
                        className="h-6 w-6 p-0 mt-1.5 text-muted-foreground hover:text-red-500"
                        title="Remove variation"
                      >
                        <X className="w-3.5 h-3.5" />
                      </Button>
                      {slot.status === 'running' && (
                        <Loader2 className="w-3 h-3 animate-spin text-blue-500 mt-2.5 shrink-0" />
                      )}
                      {slot.status === 'error' && (
                        <span className="text-xs text-red-500 mt-2 shrink-0">{slot.error}</span>
                      )}
                    </div>
                    {parseError && (
                      <div className="text-xs text-red-500 mt-0.5 ml-[152px]">{parseError}</div>
                    )}
                  </div>
                )
              })}
            </div>

            {/* Separator */}
            <div className="h-8 w-px bg-border" />

            {/* Run Button */}
            <Button
              onClick={() => runAllBacktests()}
              disabled={loading || isRehydrating || !selectedProfile || !startDate || !endDate}
              className="bg-green-600 hover:bg-green-700 px-6"
            >
              {loading ? 'Running...' : (
                <span className="flex items-center gap-2">
                  <PlayCircle className="w-4 h-4" />
                  {runs.length > 1 ? `Run Backtests (${runs.length})` : 'Run Backtest'}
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
          {/* Results Tabs */}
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
                {runs.map((slot, i) => {
                  const tabLabel = i === 0 ? 'Results: Base Profile' : `Results: v${i} Profile`
                  return (
                  <TabsTrigger
                    key={`run-${i}`}
                    active={resultsTab === `run-${i}`}
                    onClick={() => store.setResultsTab(`run-${i}`)}
                  >
                    <BarChart3 className="w-3.5 h-3.5 mr-1" />
                    {tabLabel}
                    {slot.status === 'running' && (
                      <Loader2 className="w-3 h-3 animate-spin ml-1" />
                    )}
                  </TabsTrigger>
                  )
                })}
                {hasMultipleRuns && (
                  <TabsTrigger
                    active={resultsTab === 'compare'}
                    onClick={() => store.setResultsTab('compare')}
                  >
                    <GitCompareArrows className="w-3.5 h-3.5 mr-1" />
                    Compare
                  </TabsTrigger>
                )}
                <TabsTrigger
                  active={resultsTab === 'profile'}
                  onClick={() => store.setResultsTab('profile')}
                >
                  <FileJson className="w-3.5 h-3.5 mr-1" />
                  Base Profile Snapshot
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
                className="h-7 py-0.5 text-xs w-auto min-w-[160px] text-white"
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
          ) : resultsTab.startsWith('run-') ? (
            (() => {
              const idx = parseInt(resultsTab.split('-')[1])
              const slot = runs[idx]
              const slotCompletedAt = slot?.completedAt
              const slotRunId = slot?.runId
              return slotCompletedAt ? (
                <div className="text-xs text-muted-foreground mb-3 -mt-2 flex items-center gap-2">
                  For backtest run on {new Date(slotCompletedAt).toLocaleString()}
                  {slotRunId && (
                    <span
                      className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-purple-500/10 text-purple-400 border border-purple-500/20 cursor-pointer hover:text-purple-300 transition-colors"
                      onClick={() => navigator.clipboard.writeText(slotRunId)}
                      title={`Copy run ID: ${slotRunId}`}
                    >
                      BT: {slotRunId.substring(0, 8)}
                    </span>
                  )}
                </div>
              ) : null
            })()
          ) : null}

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
                      const highlighted = line
                        .replace(/^(\s*)("[\w_]+")(:\s*)/g, '$1<span class="text-purple-400">$2</span>$3')
                        .replace(/:\s*("(?:[^"\\]|\\.)*")([,\s]*$)/g, ': <span class="text-green-400">$1</span>$2')
                        .replace(/:\s*(-?\d+\.?\d*)([,\s]*$)/g, ': <span class="text-amber-400">$1</span>$2')
                        .replace(/:\s*(true|false)([,\s]*$)/g, ': <span class="text-blue-400">$1</span>$2')
                        .replace(/:\s*(null)([,\s]*$)/g, ': <span class="text-red-400">$1</span>$2')
                        .replace(/([[{}\]])/g, '<span class="text-zinc-500">$1</span>')
                      return <span key={i} dangerouslySetInnerHTML={{ __html: highlighted + '\n' }} />
                    })}
                  </pre>
                )}
              </CardContent>
            </Card>
          )}

          {/* Run Result Tabs */}
          {resultsTab.startsWith('run-') && (() => {
            const idx = parseInt(resultsTab.split('-')[1])
            const slot = runs[idx]
            if (!slot) return null

            if (loading && slot.status === 'running') {
              return (
                <Card>
                  <CardContent className="flex items-center justify-center h-64">
                    <div className="text-center">
                      <div className="flex items-center justify-center gap-3 mb-2">
                        <Loader2 className="w-5 h-5 animate-spin text-blue-500" />
                        <div className="text-lg font-semibold">Running backtest{runs.length > 1 ? ` (${slot.label})` : ''}...</div>
                      </div>
                      <div className="text-sm text-muted-foreground mb-1">
                        {startDate === endDate ? startDate : `${startDate} to ${endDate}`}
                      </div>
                      <div className="text-sm text-muted-foreground mb-4">
                        Processing trade alerts and calculating results
                      </div>
                      <Button
                        variant="destructive"
                        onClick={stopAllBacktests}
                        className="mt-2"
                      >
                        Stop {runs.length > 1 ? 'All Backtests' : 'Backtest'}
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              )
            }

            if (!slot.result) {
              return (
                <Card>
                  <CardContent className="flex items-center justify-center h-64">
                    <div className="text-center text-muted-foreground">
                      {slot.status === 'error' ? (
                        <>
                          <div className="text-lg mb-2 text-red-500">Error</div>
                          <div className="text-sm">{slot.error}</div>
                        </>
                      ) : (
                        <>
                          <div className="text-lg mb-2">No results yet</div>
                          <div className="text-sm">Select dates and a profile, then run a backtest</div>
                        </>
                      )}
                    </div>
                  </CardContent>
                </Card>
              )
            }

            return (
              <BacktestRunPanel
                result={slot.result}
                selectedDay={selectedDay}
                onDaySelect={(day) => store.setSelectedDay(day)}
                onNavigateToDay={(date) => {
                  // Pin this specific run so Dashboard/Alerts use it instead of resolving latest
                  if (slot.runId) {
                    const dateRange = slot.result?.date_range
                    const dateStart = dateRange?.start ?? date
                    const dateEnd = dateRange?.end ?? date
                    usePositionsStore.getState().setPinnedRun({
                      id: slot.runId,
                      dateStart,
                      dateEnd,
                    })
                    usePositionsStore.getState().setBacktestRunId(slot.runId)
                    usePositionsStore.getState().setExcludeBacktest(false)
                  }
                  enterHistoricalMode(date, selectedProfile, slot.result?.daily_results?.find(d => d.date === date)?.pnl_dollars ?? slot.result?.total_pnl_dollars ?? 0)
                  setActiveTab('dashboard')
                }}
                onExport={handleExport}
                anomalyCount={anomalyCount}
              />
            )
          })()}

          {/* Compare Tab */}
          {resultsTab === 'compare' && hasMultipleRuns && (
            <ComparePanel runs={runs} selectedDay={selectedDay} />
          )}

          {/* Data Checks Tab */}
          {resultsTab === 'datacheck' && (
            <div className="space-y-4">
              {availabilityLoading && (
                <div className="flex items-center gap-2 text-muted-foreground p-3 bg-muted/30 rounded">
                  <Database className="w-4 h-4 animate-pulse" />
                  <span>Checking data availability...</span>
                </div>
              )}

              {!availabilityResult && !availabilityLoading && (
                <div className="flex items-center justify-center h-32 text-muted-foreground text-sm">
                  No availability check yet. Click Set or the refresh button to check.
                </div>
              )}

              {availabilityResult && (
                <div className="space-y-4">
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
                          const baseType = req.data_type === 'trade_alerts' ? 'Trade Alerts' :
                                          req.data_type.charAt(0).toUpperCase() + req.data_type.slice(1)
                          const levelSources = ['KDL', 'VPL', 'MA']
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

      {primeStale && (
        <EmatagPrimeStaleModal
          open={!!primeStale}
          onOpenChange={(o) => {
            if (!o) setPrimeStale(null)
          }}
          payload={primeStale}
          onRunAnyway={() => {
            setPrimeStale(null)
            void runAllBacktests({ forceStaleEmatag: true })
          }}
        />
      )}
    </div>
  )
}
