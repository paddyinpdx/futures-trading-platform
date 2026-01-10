import { useState, useEffect, useCallback } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Settings, ExternalLink, History, PlayCircle, Database, Trash2 } from 'lucide-react'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { api } from '@/api/client'
import { useSystemStore } from '@/stores/useSystemStore'
import type { TradingProfile, BacktestRun, PreflightResponse } from '@/api/types'

interface AvailableDate {
  date: string
  signal_count: number
  price_snapshots: number
}

interface BacktestResult {
  date?: string
  date_range?: { start: string; end: string; days: number }
  params: any
  alerts_found: number
  alerts_skipped: number
  trades: number
  wins: number
  losses: number
  win_rate: number
  total_pnl_dollars: number
  avg_win_dollars: number
  avg_loss_dollars: number
  profit_factor: number
  max_drawdown_pct: number
  tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
  time_of_day_analysis?: Record<string, { count: number; wins: number; win_rate: number; total_pnl: number; avg_pnl: number }>
  daily_results?: Array<{ date: string; trades: number; pnl: number; win_rate: number }>
  trade_log?: string[]
  trades_detail?: any[]
  skipped_alerts?: any[]
}

// Helper function to colorize trade log entries
function colorizeTradeLog(log: string) {
  const parts: { text?: string; className?: string; tags?: string[] }[] = []
  let remaining = log

  // Extract time (first part before action)
  const timeMatch = remaining.match(/^(\d{2}:\d{2})\s+/)
  if (timeMatch) {
    parts.push({ text: timeMatch[1] + ' ', className: 'text-muted-foreground' })
    remaining = remaining.slice(timeMatch[0].length)
  }

  // Match action (OPEN/CLOSE/SKIP)
  const actionMatch = remaining.match(/^(OPEN|CLOSE|SKIP)\s+/)
  if (actionMatch) {
    const action = actionMatch[1]
    const color = action === 'OPEN' ? 'text-blue-400' : action === 'CLOSE' ? 'text-orange-400' : 'text-yellow-400'
    parts.push({ text: action + ' ', className: `font-bold ${color}` })
    remaining = remaining.slice(actionMatch[0].length)
  }

  // Match option type (CALL/PUT) or direction (BULLISH/BEARISH)
  const typeMatch = remaining.match(/^(CALL|PUT|BULLISH|BEARISH)\s+/)
  if (typeMatch) {
    const type = typeMatch[1]
    const color = type === 'CALL' || type === 'BULLISH' ? 'text-green-400' : 'text-red-400'
    parts.push({ text: type + ' ', className: `font-semibold ${color}` })
    remaining = remaining.slice(typeMatch[0].length)
  }

  // Match everything up to tags or exit reason
  const beforeTagsMatch = remaining.match(/^(.*?), tags: \[(.+?)\](.*)$/)
  if (beforeTagsMatch) {
    parts.push({ text: beforeTagsMatch[1] })
    // Extract tags
    const tagsStr = beforeTagsMatch[2]
    const tags = tagsStr.split(',').map(t => t.trim().replace(/['"]/g, ''))
    parts.push({ tags })
    remaining = beforeTagsMatch[3]
  } else {
    // No tags, match everything up to exit reason or P&L
    const beforeReasonMatch = remaining.match(/^(.*?)\s+-\s+/)
    if (beforeReasonMatch) {
      parts.push({ text: beforeReasonMatch[1] + ' - ' })
      remaining = remaining.slice(beforeReasonMatch[0].length)
    }
  }

  // Match exit reason
  const reasonMatch = remaining.match(/^(direction_change|stop_loss|profit_target|breakeven|eod_close|runner_partial)\s+/)
  if (reasonMatch) {
    const reason = reasonMatch[1]
    const color = reason === 'profit_target' ? 'text-green-400' :
                  reason === 'stop_loss' ? 'text-red-400' :
                  'text-cyan-400'
    parts.push({ text: reason + ' ', className: `font-medium ${color}` })
    remaining = remaining.slice(reasonMatch[0].length)
  }

  // Match P&L percentage
  const pnlMatch = remaining.match(/\(([+-]\d+%)\)/)
  if (pnlMatch) {
    const pnl = pnlMatch[1]
    const color = pnl.startsWith('+') ? 'text-green-400' : 'text-red-400'
    const before = remaining.slice(0, pnlMatch.index)
    parts.push({ text: before })
    parts.push({ text: '(' + pnl + ')', className: `font-bold ${color}` })
    remaining = remaining.slice((pnlMatch.index || 0) + pnlMatch[0].length)
  }

  // Add any remaining text
  if (remaining && remaining.trim()) {
    parts.push({ text: remaining })
  }

  return parts
}

export function Backtest() {
  const { setActiveTab } = useSystemStore()

  // Date selection state
  const [availableDates, setAvailableDates] = useState<AvailableDate[]>([])
  const [selectedDate, setSelectedDate] = useState<string>('')
  const [dateRangeMode, setDateRangeMode] = useState<boolean>(true)
  const [startDate, setStartDate] = useState<string>('')
  const [endDate, setEndDate] = useState<string>('')

  // UI state
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string>('')
  const [resultsTab, setResultsTab] = useState<'latest' | 'history' | 'datacheck'>('latest')

  // Results state
  const [result, setResult] = useState<BacktestResult | null>(null)
  const [multiProfileResults, setMultiProfileResults] = useState<Record<string, BacktestResult> | null>(null)
  const [selectedProfileTab, setSelectedProfileTab] = useState<string>('')

  // Profile selection (up to 4 profiles for comparison)
  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const [selectedProfiles, setSelectedProfiles] = useState<string[]>([])

  // Backtest history
  const [historyRuns, setHistoryRuns] = useState<BacktestRun[]>([])
  const [historyLoading, setHistoryLoading] = useState(false)

  // Custom signals
  const [useCustomSignals, setUseCustomSignals] = useState(false)
  const [customSignalsCsv, setCustomSignalsCsv] = useState('')

  // Preflight check state
  const [preflightResult, setPreflightResult] = useState<PreflightResponse | null>(null)
  const [preflightCheckedAt, setPreflightCheckedAt] = useState<Date | null>(null)
  const [preflightLoading, setPreflightLoading] = useState(false)
  const [showClearCacheConfirm, setShowClearCacheConfirm] = useState(false)
  const [, setForceUpdate] = useState(0) // Used to trigger re-render after cache changes

  // Preflight cache helpers - stores each date individually
  const PREFLIGHT_CACHE_KEY = 'keryx-preflight-cache'
  const PREFLIGHT_CACHE_TTL = 60 * 60 * 1000 // 1 hour in ms

  interface PreflightCacheEntry {
    trade_alerts: PreflightResponse['trade_alerts']
    market_conditions: PreflightResponse['market_conditions']
    levels: PreflightResponse['levels']
    zones: PreflightResponse['zones']
    checkedAt: string
  }

  const getDateFromCache = (date: string): PreflightCacheEntry | null => {
    try {
      const cache = localStorage.getItem(PREFLIGHT_CACHE_KEY)
      if (!cache) return null
      const parsed = JSON.parse(cache) as Record<string, PreflightCacheEntry>
      const entry = parsed[date]
      if (!entry) return null
      const checkedAt = new Date(entry.checkedAt)
      if (Date.now() - checkedAt.getTime() > PREFLIGHT_CACHE_TTL) {
        return null // Expired
      }
      return entry
    } catch {
      return null
    }
  }

  const setDateInCache = (date: string, data: PreflightCacheEntry) => {
    try {
      const cache = localStorage.getItem(PREFLIGHT_CACHE_KEY)
      const parsed = cache ? JSON.parse(cache) : {}
      parsed[date] = data
      localStorage.setItem(PREFLIGHT_CACHE_KEY, JSON.stringify(parsed))
    } catch {
      // Ignore localStorage errors
    }
  }

  const removeDateFromCache = (date: string) => {
    try {
      const cache = localStorage.getItem(PREFLIGHT_CACHE_KEY)
      if (!cache) return
      const parsed = JSON.parse(cache)
      delete parsed[date]
      localStorage.setItem(PREFLIGHT_CACHE_KEY, JSON.stringify(parsed))
      setForceUpdate(n => n + 1) // Trigger re-render
    } catch {
      // Ignore localStorage errors
    }
  }

  const clearAllCache = () => {
    localStorage.removeItem(PREFLIGHT_CACHE_KEY)
    setPreflightResult(null)
    setPreflightCheckedAt(null)
    setForceUpdate(n => n + 1) // Trigger re-render
  }

  // Check if we have cached data for the requested dates
  const getPreflightFromCache = (startDate: string, endDate?: string): { result: PreflightResponse; checkedAt: Date } | null => {
    const startEntry = getDateFromCache(startDate)
    if (!startEntry) return null

    // For single date mode
    if (!endDate || endDate === startDate) {
      return {
        result: {
          date: startDate,
          end_date: null,
          ticker: null,
          trade_alerts: startEntry.trade_alerts,
          market_conditions: startEntry.market_conditions,
          levels: startEntry.levels,
          zones: startEntry.zones,
          end_date_data: null
        },
        checkedAt: new Date(startEntry.checkedAt)
      }
    }

    // For date range mode, need both dates cached
    const endEntry = getDateFromCache(endDate)
    if (!endEntry) return null

    // Use the older checkedAt time
    const startCheckedAt = new Date(startEntry.checkedAt)
    const endCheckedAt = new Date(endEntry.checkedAt)
    const olderCheckedAt = startCheckedAt < endCheckedAt ? startCheckedAt : endCheckedAt

    return {
      result: {
        date: startDate,
        end_date: endDate,
        ticker: null,
        trade_alerts: startEntry.trade_alerts,
        market_conditions: startEntry.market_conditions,
        levels: startEntry.levels,
        zones: startEntry.zones,
        end_date_data: {
          trade_alerts: endEntry.trade_alerts,
          market_conditions: endEntry.market_conditions,
          levels: endEntry.levels,
          zones: endEntry.zones
        }
      },
      checkedAt: olderCheckedAt
    }
  }

  // Store each date's data individually so range checks populate cache for single date lookups
  const storePreflightInCache = (result: PreflightResponse) => {
    const now = new Date().toISOString()

    // Store start date data
    setDateInCache(result.date, {
      trade_alerts: result.trade_alerts,
      market_conditions: result.market_conditions,
      levels: result.levels,
      zones: result.zones,
      checkedAt: now
    })

    // Store end date data if present
    if (result.end_date && result.end_date_data) {
      setDateInCache(result.end_date, {
        trade_alerts: result.end_date_data.trade_alerts,
        market_conditions: result.end_date_data.market_conditions,
        levels: result.end_date_data.levels,
        zones: result.end_date_data.zones,
        checkedAt: now
      })
    }
  }

  // Get all cached preflight entries for display
  const getAllCachedPreflights = (): Array<{ date: string; data: PreflightCacheEntry }> => {
    try {
      const cache = localStorage.getItem(PREFLIGHT_CACHE_KEY)
      if (!cache) return []
      const parsed = JSON.parse(cache) as Record<string, PreflightCacheEntry>
      return Object.entries(parsed)
        .map(([date, data]) => ({ date, data }))
        .filter(entry => {
          // Filter out invalid or expired entries
          if (!entry.data?.trade_alerts || typeof entry.data.trade_alerts.total !== 'number') return false
          if (!entry.data?.checkedAt) return false
          const checkedAt = new Date(entry.data.checkedAt)
          return Date.now() - checkedAt.getTime() <= PREFLIGHT_CACHE_TTL
        })
        .sort((a, b) => new Date(b.data.checkedAt).getTime() - new Date(a.data.checkedAt).getTime())
    } catch {
      return []
    }
  }

  // Get cached dates within a date range (sorted by date ascending)
  const getCachedDatesInRange = (start: string, end: string): Array<{ date: string; data: PreflightCacheEntry }> => {
    const allCached = getAllCachedPreflights()
    return allCached
      .filter(entry => entry.date >= start && entry.date <= end)
      .sort((a, b) => a.date.localeCompare(b.date))
  }

  // Load profiles
  const loadProfiles = useCallback(async () => {
    try {
      const data = await api.getTradingProfiles()
      setProfiles(data.profiles)
      // Auto-select DEFAULT profile if available
      if (data.profiles.length > 0) {
        const activeProfile = data.profiles.find(p => p.is_active)
        const defaultProfile = data.profiles.find(p => p.name === 'DEFAULT')
        if (activeProfile) {
          setSelectedProfiles([activeProfile.name])
        } else if (defaultProfile) {
          setSelectedProfiles([defaultProfile.name])
        }
      }
    } catch (error) {
      console.error('Failed to load profiles:', error)
    }
  }, [])

  // Load backtest history
  const loadHistory = useCallback(async () => {
    try {
      setHistoryLoading(true)
      const data = await api.getBacktestRuns(20)
      setHistoryRuns(data.runs)
    } catch (error) {
      console.error('Failed to load backtest history:', error)
    } finally {
      setHistoryLoading(false)
    }
  }, [])

  useEffect(() => {
    loadAvailableDates()
    loadProfiles()
    loadHistory()
  }, [loadProfiles, loadHistory])

  // Auto-select default date range (most recent to 30 days back)
  useEffect(() => {
    if (availableDates.length > 0) {
      // End date = most recent (first in array)
      const mostRecent = availableDates[0].date
      setEndDate(mostRecent)

      // Calculate 30 days back
      const thirtyDaysBack = new Date(mostRecent)
      thirtyDaysBack.setDate(thirtyDaysBack.getDate() - 30)
      const thirtyDaysBackStr = thirtyDaysBack.toISOString().split('T')[0]

      // Find all dates within the 30-day range
      const datesInRange = availableDates.filter(d => d.date >= thirtyDaysBackStr)

      // Start date = earliest date in range (last element of filtered array)
      const earliestInRange = datesInRange.length > 0
        ? datesInRange[datesInRange.length - 1].date
        : availableDates[availableDates.length - 1].date

      setStartDate(earliestInRange)
    }
  }, [availableDates])

  const loadAvailableDates = async () => {
    try {
      const response = await fetch('/api/backtest/available-dates')
      const data = await response.json()
      setAvailableDates(data.available_dates || [])

      // Auto-select most recent date
      if (data.available_dates && data.available_dates.length > 0) {
        setSelectedDate(data.available_dates[0].date)
      }
    } catch (err) {
      console.error('Failed to load available dates:', err)
      setError('Failed to load available dates')
    }
  }

  // Generate all dates between start and end (inclusive)
  const getDateRange = (start: string, end: string): string[] => {
    const dates: string[] = []
    const startDate = new Date(start + 'T12:00:00')
    const endDate = new Date(end + 'T12:00:00')
    const current = new Date(startDate)
    while (current <= endDate) {
      dates.push(current.toISOString().split('T')[0])
      current.setDate(current.getDate() + 1)
    }
    return dates
  }

  const runPreflightCheck = async (forceRefresh = false) => {
    // Switch to data check tab
    setResultsTab('datacheck')

    if (dateRangeMode) {
      // Date range mode - check every day in the range
      if (!startDate || !endDate) return

      const datesToCheck = getDateRange(startDate, endDate)

      // Check which dates need fetching (not in cache or force refresh)
      const datesToFetch = forceRefresh
        ? datesToCheck
        : datesToCheck.filter(d => !getDateFromCache(d))

      if (datesToFetch.length === 0) {
        // All dates cached - just show the result for start date
        const cached = getPreflightFromCache(startDate, endDate)
        if (cached) {
          setPreflightResult(cached.result)
          setPreflightCheckedAt(cached.checkedAt)
        }
        return
      }

      setPreflightLoading(true)
      setPreflightResult(null)
      setPreflightCheckedAt(null)

      try {
        // Fetch all dates in parallel
        await Promise.all(
          datesToFetch.map(async (date) => {
            const result = await api.preflightCheck(date)
            storePreflightInCache(result)
          })
        )

        // After all fetched, show the combined result for start/end
        const cached = getPreflightFromCache(startDate, endDate)
        if (cached) {
          setPreflightResult(cached.result)
          setPreflightCheckedAt(new Date())
        }
      } catch (err) {
        console.error('Preflight check failed:', err)
      } finally {
        setPreflightLoading(false)
      }
    } else {
      // Single date mode
      if (!selectedDate) return

      // Check cache first (unless forcing refresh)
      if (!forceRefresh) {
        const cached = getPreflightFromCache(selectedDate)
        if (cached) {
          setPreflightResult(cached.result)
          setPreflightCheckedAt(cached.checkedAt)
          return
        }
      }

      setPreflightLoading(true)
      setPreflightResult(null)
      setPreflightCheckedAt(null)
      try {
        const result = await api.preflightCheck(selectedDate)
        setPreflightResult(result)
        setPreflightCheckedAt(new Date())
        storePreflightInCache(result)
      } catch (err) {
        console.error('Preflight check failed:', err)
      } finally {
        setPreflightLoading(false)
      }
    }
  }

  const runBacktest = async () => {
    if (dateRangeMode) {
      if (!startDate || !endDate) {
        setError('Please select start and end dates')
        return
      }
    } else {
      if (!selectedDate) {
        setError('Please select a date')
        return
      }
    }

    if (selectedProfiles.length === 0) {
      setError('Please select at least one profile')
      return
    }

    setLoading(true)
    setError('')
    setResult(null)
    setMultiProfileResults(null)
    setResultsTab('latest')

    try {
      // Helper to build request body for a profile
      const buildRequestBody = (profileName: string) => {
        const requestBody: any = {
          profile_name: profileName,
          save_run: true // Always save runs for history
        }

        // Add date or date_range
        if (dateRangeMode) {
          requestBody.date_range = { start: startDate, end: endDate }
        } else {
          requestBody.date = selectedDate
        }

        // Add custom signals if enabled
        if (useCustomSignals && customSignalsCsv.trim()) {
          requestBody.custom_signals = customSignalsCsv.trim()
        }

        return requestBody
      }

      // If multiple profiles selected, run comparison
      if (selectedProfiles.length > 1) {
        const results: Record<string, BacktestResult> = {}

        // Run all selected profiles in parallel
        await Promise.all(
          selectedProfiles.map(async (profileName) => {
            console.log(`[Backtest] Running profile: ${profileName}`)
            const requestBody = buildRequestBody(profileName)

            const response = await fetch('/api/backtest', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(requestBody)
            })

            const data = await response.json()
            console.log(`[Backtest] ${profileName} result:`, {
              pnl: data.total_pnl_dollars,
              winRate: data.win_rate,
              trades: data.trades,
              profile: profileName
            })
            if (!data.error) {
              results[profileName] = data
            }
          })
        )

        setMultiProfileResults(results)
        // Default to the profile with highest P&L
        const bestProfile = Object.entries(results)
          .sort(([, a], [, b]) => b.total_pnl_dollars - a.total_pnl_dollars)[0]?.[0]
        if (bestProfile) {
          setSelectedProfileTab(bestProfile)
        }
      } else {
        // Single profile backtest
        const profileName = selectedProfiles[0]
        const requestBody = buildRequestBody(profileName)

        const response = await fetch('/api/backtest', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(requestBody)
        })

        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`)
        }

        const data = await response.json()

        if (data.error) {
          setError(data.error)
        } else {
          setResult(data)
        }
      }

      // Refresh history after running backtest
      loadHistory()
    } catch (err: any) {
      console.error('Backtest failed:', err)
      setError(err.message || 'Backtest failed')
    } finally {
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
          <Card>
            <CardHeader>
              <CardTitle>Configuration</CardTitle>
            </CardHeader>
            <CardContent className="space-y-6">
              {/* ===== STEP 1: TRADES ===== */}
              <div className="relative pb-6 border-b-2 border-blue-500/20">
                <div className="flex items-center gap-2 mb-3">
                  <div className="flex items-center justify-center w-7 h-7 rounded-full bg-blue-500 text-white text-sm font-bold shrink-0">1</div>
                  <div>
                    <h3 className="text-sm font-semibold">Trade Alert Date(s)</h3>
                    <p className="text-xs text-muted-foreground">Select a date or date range for backtesting</p>
                  </div>
                </div>

                <div className="pl-9 space-y-3">
                  {/* Date Mode Toggle */}
                  <div className="flex gap-2">
                    <button
                      onClick={() => setDateRangeMode(true)}
                      className={`flex-1 py-2 px-3 rounded text-sm font-medium transition-colors ${
                        dateRangeMode
                          ? 'bg-blue-500 text-white'
                          : 'bg-secondary text-secondary-foreground hover:bg-secondary/80'
                      }`}
                      disabled={loading}
                    >
                      Date Range
                    </button>
                    <button
                      onClick={() => setDateRangeMode(false)}
                      className={`flex-1 py-2 px-3 rounded text-sm font-medium transition-colors ${
                        !dateRangeMode
                          ? 'bg-blue-500 text-white'
                          : 'bg-secondary text-secondary-foreground hover:bg-secondary/80'
                      }`}
                      disabled={loading}
                    >
                      Single Day
                    </button>
                  </div>

                  {/* Date Pickers */}
                  {!dateRangeMode ? (
                    /* Single Date Picker */
                    <>
                      <select
                        value={selectedDate}
                        onChange={(e) => setSelectedDate(e.target.value)}
                        className="w-full p-2 border rounded bg-background"
                        disabled={loading}
                      >
                        <option value="">Select date...</option>
                        {availableDates.map((date) => (
                          <option key={date.date} value={date.date}>
                            {new Date(date.date + 'T12:00:00').toLocaleDateString('en-US', {
                              weekday: 'short',
                              month: 'short',
                              day: 'numeric'
                            })} ({date.signal_count} trade alerts)
                          </option>
                        ))}
                      </select>
                    </>
                  ) : (
                    /* Date Range Pickers */
                    <div className="space-y-2">
                      <div>
                        <label className="text-xs text-muted-foreground mb-1 block">Start Date</label>
                        <select
                          value={startDate}
                          onChange={(e) => setStartDate(e.target.value)}
                          className="w-full p-2 border rounded bg-background text-sm"
                          disabled={loading}
                        >
                          <option value="">Select start...</option>
                          {availableDates.map((date) => (
                            <option key={date.date} value={date.date}>
                              {new Date(date.date + 'T12:00:00').toLocaleDateString('en-US', {
                                weekday: 'short',
                                month: 'short',
                                day: 'numeric'
                              })}
                            </option>
                          ))}
                        </select>
                      </div>
                      <div>
                        <label className="text-xs text-muted-foreground mb-1 block">End Date</label>
                        <select
                          value={endDate}
                          onChange={(e) => setEndDate(e.target.value)}
                          className="w-full p-2 border rounded bg-background text-sm"
                          disabled={loading}
                        >
                          <option value="">Select end...</option>
                          {availableDates.map((date) => (
                            <option key={date.date} value={date.date}>
                              {new Date(date.date + 'T12:00:00').toLocaleDateString('en-US', {
                                weekday: 'short',
                                month: 'short',
                                day: 'numeric'
                              })}
                            </option>
                          ))}
                        </select>
                      </div>
                      {startDate && endDate && (
                        <div className="mt-2 text-xs text-muted-foreground">
                          📅 {Math.abs(new Date(endDate + 'T12:00:00').getTime() - new Date(startDate + 'T12:00:00').getTime()) / (1000 * 60 * 60 * 24) + 1} days selected
                        </div>
                      )}
                    </div>
                  )}

                  {/* Preflight Check Button */}
                  <div className="pt-3 border-t mt-3">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => runPreflightCheck(false)}
                      disabled={preflightLoading || (dateRangeMode ? !startDate || !endDate : !selectedDate)}
                      className="text-xs border-orange-400/50 text-orange-400 hover:bg-orange-400/10 hover:text-orange-300"
                    >
                      <Database className="w-3 h-3 mr-1" />
                      {preflightLoading ? 'Checking...' : 'Check Data Availability'}
                    </Button>
                  </div>
                </div>
              </div>

              {/* ===== STEP 2: TRADE ALERT SOURCE ===== */}
              <div className="relative pb-6 border-b-2 border-green-500/20">
                <div className="flex items-center gap-2 mb-3">
                  <div className="flex items-center justify-center w-7 h-7 rounded-full bg-green-500 text-white text-sm font-bold shrink-0">2</div>
                  <div>
                    <h3 className="text-sm font-semibold">Trade Alert Source</h3>
                    <p className="text-xs text-muted-foreground">Select the set of raw trade alerts that are fed into the qualifier</p>
                  </div>
                </div>

                <div className="pl-9 space-y-3">
                  {/* Alert Source Radio Buttons */}
                  <div className="space-y-2">
                    <div className="flex items-center gap-2">
                      <input
                        type="radio"
                        id="useOriginalAlerts"
                        name="alertSource"
                        checked={!useCustomSignals}
                        onChange={() => setUseCustomSignals(false)}
                        disabled={loading}
                        className="w-4 h-4"
                      />
                      <label htmlFor="useOriginalAlerts" className="text-sm font-medium cursor-pointer">
                        Use original trade alerts
                      </label>
                    </div>
                    <div className="flex items-center gap-2">
                      <input
                        type="radio"
                        id="useRevisedAlerts"
                        name="alertSource"
                        checked={useCustomSignals}
                        onChange={() => setUseCustomSignals(true)}
                        disabled={loading}
                        className="w-4 h-4"
                      />
                      <label htmlFor="useRevisedAlerts" className="text-sm font-medium cursor-pointer">
                        Use revised trade alerts from updated indicator
                      </label>
                    </div>
                  </div>

                  {/* Show CSV input if revised alerts selected */}
                  {useCustomSignals && (
                    <div className="pl-6">
                      <label className="text-xs text-muted-foreground mb-1 block">
                        Paste from TradingView Pine Logs (auto-detects format)
                      </label>
                      <textarea
                        value={customSignalsCsv}
                        onChange={(e) => setCustomSignalsCsv(e.target.value)}
                        placeholder="[2025-12-19T06:35:00.000-08:00]: SPX,bullish,6827.00,82,Multi-Candle Reversal signal&#10;[2025-12-19T09:15:00.000-08:00]: SPX,bearish,6845.00,78,Engulfment signal"
                        className="w-full p-2 border rounded bg-background text-xs font-mono"
                        rows={6}
                        disabled={loading}
                      />
                      <div className="text-xs text-muted-foreground mt-1">
                        Copy all from TradingView Pine Logs panel (includes timestamps automatically)
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {/* ===== STEP 3: TRADING PROFILE ===== */}
              <div className="relative pb-6">
                <div className="flex items-center gap-2 mb-3">
                  <div className="flex items-center justify-center w-7 h-7 rounded-full bg-purple-500 text-white text-sm font-bold shrink-0">3</div>
                  <div>
                    <h3 className="text-sm font-semibold">Trading Profile</h3>
                    <p className="text-xs text-muted-foreground">Select up to 4 profiles to compare</p>
                  </div>
                </div>

                <div className="pl-9 space-y-4">
                  {/* Profile Selection */}
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <label className="text-sm font-medium">Select Profiles</label>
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
                            type="checkbox"
                            id={`profile-${profile.name}`}
                            checked={selectedProfiles.includes(profile.name)}
                            onChange={(e) => {
                              if (e.target.checked) {
                                if (selectedProfiles.length < 4) {
                                  setSelectedProfiles([...selectedProfiles, profile.name])
                                }
                              } else {
                                setSelectedProfiles(selectedProfiles.filter(p => p !== profile.name))
                              }
                            }}
                            disabled={loading || (!selectedProfiles.includes(profile.name) && selectedProfiles.length >= 4)}
                            className="cursor-pointer disabled:cursor-not-allowed"
                          />
                          <label htmlFor={`profile-${profile.name}`} className="text-sm cursor-pointer flex-1">
                            {profile.name}
                          </label>
                        </div>
                      ))}
                    </div>

                    {profiles.length === 0 && (
                      <div className="text-sm text-muted-foreground py-4 text-center">
                        No profiles found. Create one on the Profiles tab.
                      </div>
                    )}
                  </div>
                </div>
              </div>

              {/* Run Button */}
              <Button
                onClick={runBacktest}
                disabled={loading || selectedProfiles.length === 0 || (dateRangeMode ? (!startDate || !endDate) : !selectedDate)}
                className="w-full"
                size="lg"
              >
                {loading ? 'Running Backtest...' : (
                  <span className="flex items-center gap-2">
                    <PlayCircle className="w-5 h-5" />
                    Run Backtest {selectedProfiles.length > 1 ? `(${selectedProfiles.length} profiles)` : ''}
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
          {/* Results Tabs */}
          <div className="flex gap-2 mb-4">
            <button
              onClick={() => setResultsTab('latest')}
              className={`flex items-center gap-2 px-4 py-2 rounded-lg font-medium transition-colors ${
                resultsTab === 'latest'
                  ? 'bg-blue-500 text-white'
                  : 'bg-secondary text-secondary-foreground hover:bg-secondary/80'
              }`}
            >
              <PlayCircle className="w-4 h-4" />
              Latest Run
            </button>
            <button
              onClick={() => {
                setResultsTab('history')
                loadHistory()
              }}
              className={`flex items-center gap-2 px-4 py-2 rounded-lg font-medium transition-colors ${
                resultsTab === 'history'
                  ? 'bg-blue-500 text-white'
                  : 'bg-secondary text-secondary-foreground hover:bg-secondary/80'
              }`}
            >
              <History className="w-4 h-4" />
              History
              {historyRuns.length > 0 && (
                <Badge variant="secondary" className="ml-1 translate-y-px">{historyRuns.length}</Badge>
              )}
            </button>
            <button
              onClick={() => setResultsTab('datacheck')}
              className={`flex items-center gap-2 px-4 py-2 rounded-lg font-medium transition-colors ${
                resultsTab === 'datacheck'
                  ? 'bg-blue-500 text-white'
                  : 'bg-secondary text-secondary-foreground hover:bg-secondary/80'
              }`}
            >
              <Database className="w-4 h-4" />
              Data Checks
              {getAllCachedPreflights().length > 0 && (
                <Badge variant="secondary" className="ml-1 translate-y-px">{getAllCachedPreflights().length}</Badge>
              )}
            </button>
          </div>

          {/* Latest Run Tab */}
          {resultsTab === 'latest' && (
            <>
              {loading && (
                <Card>
                  <CardContent className="flex items-center justify-center h-64">
                    <div className="text-center">
                      <div className="text-lg font-semibold mb-2">Running backtest...</div>
                      <div className="text-sm text-muted-foreground">
                        Processing trade alerts and calculating results ⏳
                      </div>
                    </div>
                  </CardContent>
                </Card>
              )}

              {!loading && !result && !multiProfileResults && (
                <Card>
                  <CardContent className="flex items-center justify-center h-64">
                    <div className="text-center text-muted-foreground">
                      <div className="text-lg mb-2">No results yet</div>
                      <div className="text-sm">Select dates and profiles, then run a backtest</div>
                    </div>
                  </CardContent>
                </Card>
              )}

              {/* Multi-Profile Results (Profile comparison) */}
              {!loading && multiProfileResults && (
                <div className="space-y-6">
                  {/* Profile Comparison Cards */}
                  <Card>
                    <CardHeader>
                      <CardTitle>Profile Comparison</CardTitle>
                    </CardHeader>
                    <CardContent>
                      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                        {Object.entries(multiProfileResults)
                          .sort(([, a], [, b]) => b.total_pnl_dollars - a.total_pnl_dollars)
                          .map(([profileName, pr]) => (
                            <button
                              key={profileName}
                              onClick={() => setSelectedProfileTab(profileName)}
                              className={`p-3 rounded-lg border-2 transition-all cursor-pointer ${
                                selectedProfileTab === profileName
                                  ? 'border-blue-500 bg-blue-500/20 shadow-lg'
                                  : 'border-border hover:border-blue-500/50 hover:bg-blue-500/5 hover:shadow-md'
                              }`}
                            >
                              <div className="font-semibold mb-1">{profileName}</div>
                              <div className={`text-2xl font-bold ${pr.total_pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                                {pr.total_pnl_dollars >= 0 ? '+' : ''}${pr.total_pnl_dollars.toFixed(0)}
                              </div>
                              <div className="text-sm text-muted-foreground">{pr.win_rate}% WR • {pr.trades} trades</div>
                            </button>
                          ))}
                      </div>
                      <div className="text-xs text-muted-foreground mt-2 text-center">
                        Click a profile to see detailed breakdown below
                      </div>
                    </CardContent>
                  </Card>

                  {/* Selected Profile Detailed Results */}
                  {multiProfileResults[selectedProfileTab] && (() => {
                    const profileResult = multiProfileResults[selectedProfileTab]
                    return (
                      <>
                        {/* Tag Analysis */}
                        {profileResult.tag_analysis && Object.keys(profileResult.tag_analysis).length > 0 && (
                          <Card>
                            <CardHeader>
                              <CardTitle>Tag Performance Analysis</CardTitle>
                              <div className="text-sm text-blue-500 mt-1">Profile: {selectedProfileTab}</div>
                            </CardHeader>
                            <CardContent>
                              <div className="space-y-2">
                                {Object.entries(profileResult.tag_analysis)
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
                      </>
                    )
                  })()}
                </div>
              )}

              {/* Single Profile Results */}
              {!loading && result && !multiProfileResults && (
                <div className="space-y-6">
                  {/* Summary Cards */}
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                    <Card>
                      <CardContent className="pt-6">
                        <div className="text-sm text-muted-foreground">Total P&L</div>
                        <div className={`text-2xl font-bold ${result.total_pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                          {result.total_pnl_dollars >= 0 ? '+' : ''}${result.total_pnl_dollars.toFixed(0)}
                        </div>
                      </CardContent>
                    </Card>

                    <Card>
                      <CardContent className="pt-6">
                        <div className="text-sm text-muted-foreground">Win Rate</div>
                        <div className={`text-2xl font-bold ${result.win_rate >= 70 ? 'text-green-500' : result.win_rate >= 50 ? 'text-yellow-500' : 'text-red-500'}`}>
                          {result.win_rate}%
                        </div>
                        <div className="text-xs text-muted-foreground">
                          {result.wins}W / {result.losses}L
                        </div>
                      </CardContent>
                    </Card>

                    <Card>
                      <CardContent className="pt-6">
                        <div className="text-sm text-muted-foreground">Trades</div>
                        <div className="text-2xl font-bold">{result.trades}</div>
                        <div className="text-xs text-muted-foreground">
                          {result.alerts_found} alerts
                        </div>
                      </CardContent>
                    </Card>

                    <Card>
                      <CardContent className="pt-6">
                        <div className="text-sm text-muted-foreground">Profit Factor</div>
                        <div className={`text-2xl font-bold ${result.profit_factor >= 2 ? 'text-green-500' : result.profit_factor >= 1 ? 'text-yellow-500' : 'text-red-500'}`}>
                          {result.profit_factor.toFixed(1)}x
                        </div>
                      </CardContent>
                    </Card>
                  </div>

                  {/* Configuration Used - Only show for single-day backtests */}
                  {result.params && !result.date_range && (
                    <Card>
                      <CardHeader>
                        <CardTitle>Configuration Used</CardTitle>
                      </CardHeader>
                      <CardContent>
                        <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
                          <div>
                            <div className="text-muted-foreground">Profile</div>
                            <div className="font-semibold">{result.params.profile_name || selectedProfiles[0] || 'N/A'}</div>
                          </div>
                          <div>
                            <div className="text-muted-foreground">Stop Loss</div>
                            <div className="font-semibold">{result.params.stop_loss_pct || 'Profile default'}%</div>
                          </div>
                          <div>
                            <div className="text-muted-foreground">Max Open</div>
                            <div className="font-semibold">{result.params.max_open_trades || 3}</div>
                          </div>
                          <div>
                            <div className="text-muted-foreground">Min Confidence</div>
                            <div className="font-semibold">{result.params.enrichment?.min_confidence || 65}%</div>
                          </div>
                        </div>
                      </CardContent>
                    </Card>
                  )}

                  {/* Trade Timeline - Only show for single-day backtests */}
                  {!result.date_range && (
                    <Card>
                      <CardHeader>
                        <CardTitle>Trade Timeline</CardTitle>
                      </CardHeader>
                      <CardContent>
                        {result.trade_log && result.trade_log.length > 0 ? (
                          <div className="space-y-1 max-h-96 overflow-y-auto font-mono text-sm">
                            {result.trade_log.map((log, idx) => {
                              const parts = colorizeTradeLog(log)
                              return (
                                <div key={idx} className="py-1 border-b border-border/30 last:border-0 flex flex-wrap items-center gap-1">
                                  {parts.map((part, i) => {
                                    if (part.tags) {
                                      return (
                                        <span key={i} className="inline-flex gap-1 flex-wrap">
                                          {part.tags.map((tag, j) => (
                                            <Badge key={j} variant="secondary" className="text-xs font-normal">
                                              {tag}
                                            </Badge>
                                          ))}
                                        </span>
                                      )
                                    }
                                    return (
                                      <span key={i} className={part.className}>
                                        {part.text}
                                      </span>
                                    )
                                  })}
                                </div>
                              )
                            })}
                          </div>
                        ) : (
                          <div className="text-muted-foreground text-sm">No trade log available</div>
                        )}
                      </CardContent>
                    </Card>
                  )}

                  {/* Tag Analysis */}
                  {result.tag_analysis && Object.keys(result.tag_analysis).length > 0 && (
                    <Card>
                      <CardHeader>
                        <CardTitle>Tag Performance Analysis</CardTitle>
                      </CardHeader>
                      <CardContent>
                        <div className="space-y-2">
                          {Object.entries(result.tag_analysis)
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

          {/* History Tab */}
          {resultsTab === 'history' && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center justify-between">
                  <span>Backtest History</span>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setActiveTab('history')}
                    className="text-xs"
                  >
                    View Full History
                    <ExternalLink className="w-3 h-3 ml-1" />
                  </Button>
                </CardTitle>
              </CardHeader>
              <CardContent>
                {historyLoading ? (
                  <div className="text-center py-8 text-muted-foreground">Loading history...</div>
                ) : historyRuns.length === 0 ? (
                  <div className="text-center py-8 text-muted-foreground">
                    No backtest runs yet. Run a backtest to see history here.
                  </div>
                ) : (
                  <div className="space-y-2">
                    {historyRuns.slice(0, 10).map((run) => (
                      <div
                        key={run.id}
                        className="flex items-center justify-between p-3 rounded-lg border hover:border-blue-500/50 transition-colors"
                      >
                        <div>
                          <div className="flex items-center gap-2">
                            <span className="font-medium">
                              {run.name || `${new Date(run.date_range_start).toLocaleDateString()} - ${new Date(run.date_range_end).toLocaleDateString()}`}
                            </span>
                            {run.profile_name && (
                              <Badge variant="secondary" className="text-xs">{run.profile_name}</Badge>
                            )}
                            <Badge
                              variant={run.status === 'completed' ? 'default' : run.status === 'failed' ? 'destructive' : 'secondary'}
                              className="text-xs"
                            >
                              {run.status}
                            </Badge>
                          </div>
                          <div className="text-xs text-muted-foreground mt-1">
                            {new Date(run.started_at).toLocaleString()} • {run.ticker} • {run.quantity} contract(s)
                          </div>
                        </div>
                        {run.results && (
                          <div className="text-right">
                            <div className={`font-bold ${run.results.total_pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                              {run.results.total_pnl_dollars >= 0 ? '+' : ''}${run.results.total_pnl_dollars.toFixed(0)}
                            </div>
                            <div className="text-xs text-muted-foreground">
                              {run.results.win_rate.toFixed(0)}% WR • {run.results.wins + run.results.losses} trades
                            </div>
                          </div>
                        )}
                      </div>
                    ))}
                    {historyRuns.length > 10 && (
                      <div className="text-center pt-2">
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => setActiveTab('history')}
                        >
                          View all {historyRuns.length} runs →
                        </Button>
                      </div>
                    )}
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {/* Data Checks Tab */}
          {resultsTab === 'datacheck' && (() => {
            // Get current selected range for highlighting
            const selectedStart = dateRangeMode ? startDate : selectedDate
            const selectedEnd = dateRangeMode ? endDate : selectedDate
            const isInSelectedRange = (date: string) => date >= selectedStart && date <= selectedEnd

            // Get all cached dates sorted by date descending
            const allCached = getAllCachedPreflights().sort((a, b) => b.date.localeCompare(a.date))

            return (
              <div className="space-y-4">
                {/* Loading indicator */}
                {preflightLoading && (
                  <div className="flex items-center gap-2 text-muted-foreground p-3 bg-muted/30 rounded">
                    <Database className="w-4 h-4 animate-pulse" />
                    <span>Checking data availability...</span>
                  </div>
                )}

                {/* Empty state */}
                {allCached.length === 0 && !preflightLoading && (
                  <div className="flex items-center justify-center h-32 text-muted-foreground text-sm">
                    No data checks yet. Select dates and click "Check Data Availability".
                  </div>
                )}

                {/* All cached dates */}
                {allCached.length > 0 && (
                  <Card>
                    <CardHeader className="pb-2">
                      <CardTitle className="text-sm flex items-center justify-between">
                        <span>{allCached.length} dates checked</span>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => setShowClearCacheConfirm(true)}
                          className="text-xs text-muted-foreground hover:text-red-400"
                        >
                          Clear All
                        </Button>
                      </CardTitle>
                    </CardHeader>
                    <CardContent>
                      <div className="space-y-2 max-h-[800px] overflow-y-auto pr-1">
                        {allCached.map(({ date, data }) => {
                          const inRange = isInSelectedRange(date)
                          const noAlerts = data.trade_alerts.total === 0
                          return (
                            <div
                              key={date}
                              className={`p-3 rounded border text-sm ${
                                noAlerts
                                  ? 'border-red-500/30 bg-red-500/5'
                                  : inRange
                                    ? 'border-blue-500/50 bg-blue-500/5'
                                    : ''
                              }`}
                            >
                              <div className="flex items-center justify-between mb-2">
                                <div className="flex items-center gap-2">
                                  <span className="font-medium">{date}</span>
                                  {inRange && (
                                    <span className="text-[10px] px-1.5 py-0.5 rounded bg-blue-500/20 text-blue-400">
                                      selected
                                    </span>
                                  )}
                                </div>
                                <button
                                  onClick={() => removeDateFromCache(date)}
                                  className="text-red-400/60 hover:text-red-400 p-1 rounded hover:bg-red-400/10"
                                  title="Remove from cache"
                                >
                                  <Trash2 className="w-3 h-3" />
                                </button>
                              </div>
                              <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs">
                                <div>
                                  <span className="text-muted-foreground">Alerts: </span>
                                  <span className={data.trade_alerts.total > 0 ? 'text-green-500' : 'text-red-500'}>
                                    {data.trade_alerts.total}
                                  </span>
                                  {data.trade_alerts.by_type && Object.keys(data.trade_alerts.by_type).length > 0 && (
                                    <span className="text-muted-foreground ml-1">
                                      ({Object.entries(data.trade_alerts.by_type)
                                        .filter(([, v]) => v > 0)
                                        .map(([k, v]) => `${k}: ${v}`).join(', ')})
                                    </span>
                                  )}
                                </div>
                                <div>
                                  <span className="text-muted-foreground">Conditions: </span>
                                  <span className={data.market_conditions.total > 0 ? 'text-green-500' : 'text-yellow-500'}>
                                    {data.market_conditions.total}
                                  </span>
                                  {data.market_conditions.by_type && Object.keys(data.market_conditions.by_type).length > 0 && (
                                    <span className="text-muted-foreground ml-1">
                                      ({Object.entries(data.market_conditions.by_type)
                                        .filter(([, v]) => v > 0)
                                        .map(([k, v]) => `${k}: ${v}`).join(', ')})
                                    </span>
                                  )}
                                </div>
                                <div>
                                  <span className="text-muted-foreground">Levels: </span>
                                  <span className={data.levels.total > 0 ? 'text-green-500' : 'text-yellow-500'}>
                                    {data.levels.total}
                                  </span>
                                  {data.levels.by_type && Object.keys(data.levels.by_type).length > 0 && (
                                    <span className="text-muted-foreground ml-1">
                                      ({Object.entries(
                                        Object.entries(data.levels.by_type)
                                          .filter(([, v]) => v > 0)
                                          .reduce((acc, [k, v]) => {
                                            const source = k.split('|')[0]
                                            acc[source] = (acc[source] || 0) + v
                                            return acc
                                          }, {} as Record<string, number>)
                                      ).map(([k, v]) => `${k}: ${v}`).join(', ')})
                                    </span>
                                  )}
                                </div>
                                <div>
                                  <span className="text-muted-foreground">Zones: </span>
                                  <span className={data.zones.total > 0 ? 'text-green-500' : 'text-yellow-500'}>
                                    {data.zones.total}
                                  </span>
                                  {data.zones.by_type && Object.keys(data.zones.by_type).length > 0 && (
                                    <span className="text-muted-foreground ml-1">
                                      ({Object.entries(data.zones.by_type)
                                        .filter(([, v]) => v > 0)
                                        .map(([k, v]) => `${k}: ${v}`).join(', ')})
                                    </span>
                                  )}
                                </div>
                              </div>
                            </div>
                          )
                        })}
                      </div>
                    </CardContent>
                  </Card>
                )}

                {/* Clear Cache Confirmation Dialog */}
                <ConfirmDialog
                  open={showClearCacheConfirm}
                  onOpenChange={setShowClearCacheConfirm}
                  title="Clear All Cached Data"
                  description={`Are you sure you want to clear all ${allCached.length} cached data checks? This cannot be undone.`}
                  confirmText="Clear All"
                  variant="destructive"
                  onConfirm={clearAllCache}
                />
              </div>
            )
          })()}
        </div>
      </div>

    </div>
  )
}
