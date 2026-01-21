import React, { useState, useEffect, useCallback } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Settings, PlayCircle, Database, ArrowRight, RefreshCw } from 'lucide-react'
import { api } from '@/api/client'
import { useSystemStore } from '@/stores/useSystemStore'
import type { TradingProfile, PreflightResponse } from '@/api/types'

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
  params: any
  alerts_found: number
  alerts_by_source?: Record<string, number>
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
  daily_results?: Array<{ date: string; trades: number; wins: number; losses: number; pnl_dollars: number }>
  trade_log?: string[]
  trades_detail?: any[]
  skipped_alerts?: any[]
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
  const [, setIsRehydrating] = useState(!!localStorage.getItem(BACKTEST_RUN_ID_KEY))

  // Date selection state - will be rehydrated from saved run or set to most recent trading day
  const [startDate, setStartDate] = useState<string>(getToday())
  const [endDate, setEndDate] = useState<string>(getToday())

  // UI state
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string>('')
  const abortControllerRef = React.useRef<AbortController | null>(null)
  // Track if user has manually changed dates (for future use)
  const [, setDatesChangedByUser] = useState(false)
  const [resultsTab, setResultsTab] = useState<'latest' | 'datacheck'>(() => {
    // Show Results tab if we have a saved run
    return localStorage.getItem(BACKTEST_RUN_ID_KEY) ? 'latest' : 'datacheck'
  })

  // Results state - will be rehydrated from saved run
  const [result, setResult] = useState<BacktestResult | null>(null)
  const [multiProfileResults, setMultiProfileResults] = useState<Record<string, BacktestResult> | null>(null)
  const [selectedProfileTab, setSelectedProfileTab] = useState<string>(() => {
    return localStorage.getItem(BACKTEST_SELECTED_PROFILE_KEY) || ''
  })

  // Profile selection (up to 4 profiles for comparison)
  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const [selectedProfiles, setSelectedProfiles] = useState<string[]>([])

  // Preflight check state
  const [, setPreflightResult] = useState<PreflightResponse | null>(null)
  const [, setPreflightCheckedAt] = useState<Date | null>(null)
  const [preflightLoading, setPreflightLoading] = useState(false)

  // Store fetched preflight data by date (no localStorage cache)
  interface PreflightDateEntry {
    trade_alerts: PreflightResponse['trade_alerts']
    market_conditions: PreflightResponse['market_conditions']
    levels: PreflightResponse['levels']
    zones: PreflightResponse['zones']
    prices: PreflightResponse['prices']
  }
  const [preflightData, setPreflightData] = useState<Map<string, PreflightDateEntry>>(new Map())

  // Get preflight data for dates in range (sorted by date ascending)
  const getPreflightDatesInRange = (start: string, end: string): Array<{ date: string; data: PreflightDateEntry }> => {
    return Array.from(preflightData.entries())
      .filter(([date]) => date >= start && date <= end)
      .map(([date, data]) => ({ date, data }))
      .sort((a, b) => a.date.localeCompare(b.date))
  }

  // Load profiles and return the selected profile's ticker
  const loadProfiles = useCallback(async (): Promise<{ profiles: TradingProfile[]; selectedTicker: string }> => {
    try {
      const data = await api.getTradingProfiles()
      setProfiles(data.profiles)

      let selectedProfile: TradingProfile | undefined

      // Auto-select BACKTEST profile if available, otherwise DEFAULT
      if (data.profiles.length > 0) {
        const backtestProfile = data.profiles.find(p => p.name === 'BACKTEST')
        const defaultProfile = data.profiles.find(p => p.name === 'DEFAULT')
        if (backtestProfile) {
          selectedProfile = backtestProfile
          setSelectedProfiles([backtestProfile.name])
        } else if (defaultProfile) {
          selectedProfile = defaultProfile
          setSelectedProfiles([defaultProfile.name])
        } else {
          selectedProfile = data.profiles[0]
          setSelectedProfiles([data.profiles[0].name])
        }
      }

      // Get ticker from selected profile (default to SPY)
      const ticker = selectedProfile?.settings?.position?.ticker || 'SPY'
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

  // Initialize page on mount - load profiles, rehydrate or set defaults
  useEffect(() => {
    const initialize = async () => {
      // Load profiles first to get the ticker
      const { selectedTicker } = await loadProfiles()

      // Check if we have a saved run to rehydrate
      const runId = localStorage.getItem(BACKTEST_RUN_ID_KEY)

      if (runId) {
        // Rehydrate from saved run
        try {
          const run = await api.getBacktestRun(runId)
          if (run) {
            // Rehydrate dates
            setStartDate(run.date_range_start)
            setEndDate(run.date_range_end)

            // Rehydrate results
            if (run.results) {
              setResult(run.results as unknown as BacktestResult)
            }

            // Check if DA data is in date-keyed format (has date strings as keys)
            if (run.data_availability) {
              const keys = Object.keys(run.data_availability)
              // Check if first key looks like a date (YYYY-MM-DD format)
              if (keys.length > 0 && /^\d{4}-\d{2}-\d{2}$/.test(keys[0])) {
                const daMap = new Map<string, PreflightDateEntry>()
                for (const [date, data] of Object.entries(run.data_availability)) {
                  daMap.set(date, data as PreflightDateEntry)
                }
                setPreflightData(daMap)
                // Mark this end date as already checked
                setLastCheckedEndDate(run.date_range_end)
              }
            }

            // Rehydrate profile selection
            if (run.profile_name) {
              setSelectedProfiles([run.profile_name])
              setSelectedProfileTab(run.profile_name)
            }

            setResultsTab('latest')
            setIsRehydrating(false)
            return
          }
        } catch (err) {
          console.error('Failed to rehydrate from saved run:', err)
          // Clear invalid run ID
          localStorage.removeItem(BACKTEST_RUN_ID_KEY)
          setSavedRunId(null)
        }
      }

      // No saved run - set dates to most recent trading day
      const recentTradingDay = await getMostRecentTradingDay(selectedTicker)
      setStartDate(recentTradingDay)
      setEndDate(recentTradingDay)
      setIsRehydrating(false)
      // User will need to click Set to run DA check
    }

    initialize()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Persist selected profile tab to localStorage
  useEffect(() => {
    if (selectedProfileTab) {
      localStorage.setItem(BACKTEST_SELECTED_PROFILE_KEY, selectedProfileTab)
    }
  }, [selectedProfileTab])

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

  // Track the last checked date range
  const [lastCheckedEndDate, setLastCheckedEndDate] = useState<string | null>(null)

  const runPreflightCheck = async () => {
    // Switch to data check tab
    setResultsTab('datacheck')

    if (!startDate || !endDate) return
    if (selectedProfiles.length === 0) return

    const datesToCheck = getDateRange(startDate, endDate)
    const profileName = selectedProfiles[0]

    setPreflightLoading(true)
    setPreflightResult(null)
    setPreflightCheckedAt(null)
    setPreflightData(new Map()) // Clear previous data

    // Get ticker from selected profile
    const selectedProfile = profiles.find(p => p.name === profileName)
    const ticker = selectedProfile?.settings?.position?.ticker

    try {
      // Fetch all dates in parallel using preflight endpoint
      const results = await Promise.all(
        datesToCheck.map(async (date) => {
          const result = await api.preflight(date, ticker)
          return { date, result }
        })
      )

      // Store all results in state
      const newData = new Map<string, PreflightDateEntry>()
      for (const { date, result } of results) {
        newData.set(date, {
          trade_alerts: result.trade_alerts,
          market_conditions: result.market_conditions,
          levels: result.levels,
          zones: result.zones,
          prices: result.prices,
        })
      }
      setPreflightData(newData)
      setPreflightCheckedAt(new Date())
      setLastCheckedEndDate(endDate)

      // Set first result as the main result for backward compatibility
      if (results.length > 0) {
        setPreflightResult(results[0].result)
      }
    } catch (err) {
      console.error('Preflight check failed:', err)
    } finally {
      setPreflightLoading(false)
    }
  }

  // Check if the Set button should be enabled (dates changed from last check)
  const isSetButtonEnabled = endDate !== lastCheckedEndDate && !preflightLoading

  const runBacktest = async () => {
    if (!startDate || !endDate) {
      setError('Please select start and end dates')
      return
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
    // Clear previous run ID - will be replaced when new run completes
    localStorage.removeItem(BACKTEST_RUN_ID_KEY)
    setSavedRunId(null)

    // Create AbortController for this run
    const controller = new AbortController()
    abortControllerRef.current = controller

    // Determine if this is a single-day or date-range backtest
    const isSingleDay = startDate === endDate

    try {
      // Convert preflight data to object for backend storage
      const dataAvailability: Record<string, PreflightDateEntry> = {}
      preflightData.forEach((data, date) => {
        dataAvailability[date] = data
      })

      // Helper to build request body for a profile
      const buildRequestBody = (profileName: string) => {
        const requestBody: any = {
          profile_name: profileName,
          save_run: true, // Always save runs for history
          data_availability: Object.keys(dataAvailability).length > 0 ? dataAvailability : undefined
        }

        // Add date or date_range based on whether start == end
        if (isSingleDay) {
          requestBody.date = startDate
        } else {
          requestBody.date_range = { start: startDate, end: endDate }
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
              body: JSON.stringify(requestBody),
              signal: controller.signal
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
        const sortedResults = Object.entries(results)
          .sort(([, a], [, b]) => b.total_pnl_dollars - a.total_pnl_dollars)
        const bestProfile = sortedResults[0]?.[0]
        const bestResult = sortedResults[0]?.[1]
        // Get first day's P&L from daily_results, or total if single day
        const firstDayPnL = bestResult?.daily_results?.[0]?.pnl_dollars ?? bestResult?.total_pnl_dollars
        if (bestProfile) {
          setSelectedProfileTab(bestProfile)
        }
        // Store run_id from best result for rehydration
        if (bestResult?.run_id) {
          localStorage.setItem(BACKTEST_RUN_ID_KEY, bestResult.run_id)
          setSavedRunId(bestResult.run_id)
        }
        // Enter historical mode with first day of range and first day's P&L
        enterHistoricalMode(startDate, bestProfile, firstDayPnL)
      } else {
        // Single profile backtest
        const profileName = selectedProfiles[0]
        const requestBody = buildRequestBody(profileName)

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
          enterHistoricalMode(startDate, profileName, firstDayPnL)
        }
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
          <Card>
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
                          setStartDate(e.target.value)
                          setDatesChangedByUser(true)
                        }}
                        min={getTwoYearsAgo()}
                        max={endDate || getToday()}
                        disabled={loading}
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
                          setEndDate(e.target.value)
                          setDatesChangedByUser(true)
                        }}
                        min={startDate || getTwoYearsAgo()}
                        max={getToday()}
                        disabled={loading}
                        className="w-full p-2 border rounded bg-background text-sm"
                        style={{ colorScheme: 'dark' }}
                      />
                    </div>
                    {startDate && endDate && startDate !== endDate && (
                      <div className="mt-2 text-xs text-muted-foreground">
                        {Math.ceil((new Date(endDate).getTime() - new Date(startDate).getTime()) / (1000 * 60 * 60 * 24)) + 1} days selected
                      </div>
                    )}
                    {/* Set button - triggers DA check when dates change */}
                    <div className="flex justify-end mt-3">
                      <Button
                        onClick={() => runPreflightCheck()}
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
                <div className="mb-3">
                  <h3 className="text-sm font-semibold">Trading Profile</h3>
                  <p className="text-xs text-muted-foreground">Select up to 4 profiles to compare</p>
                </div>

                <div className="space-y-4">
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
                disabled={loading || selectedProfiles.length === 0 || !startDate || !endDate}
                className="w-full bg-green-600 hover:bg-green-700"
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
          {/* Results Tabs with Recheck button */}
          <div className="flex items-center justify-between mb-4">
            <Tabs>
              <TabsList>
                <TabsTrigger
                  active={resultsTab === 'datacheck'}
                  onClick={() => setResultsTab('datacheck')}
                >
                  Available Data
                </TabsTrigger>
                <TabsTrigger
                  active={resultsTab === 'latest'}
                  onClick={() => setResultsTab('latest')}
                >
                  Results
                </TabsTrigger>
              </TabsList>
            </Tabs>
            {resultsTab === 'datacheck' && (
              <Button
                onClick={() => runPreflightCheck()}
                disabled={preflightLoading || !startDate || !endDate}
                className="bg-orange-500 hover:bg-orange-600 text-white cursor-pointer px-2 py-1 h-7 gap-[3px]"
                size="sm"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                <Database className="w-3.5 h-3.5" />
              </Button>
            )}
          </div>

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
                <div className="space-y-4">
                  {/* Compact Summary Bar */}
                  <div className="p-4 rounded-lg border bg-card">
                    <div className="flex flex-wrap items-center gap-4 text-sm">
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">Alerts:</span>
                        <span className="font-medium">{result.alerts_found}</span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">Trades:</span>
                        <span className="font-medium">{result.trades}</span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">W-L:</span>
                        <span className="font-medium">{result.wins}-{result.losses}</span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">Win Rate:</span>
                        <span className={`font-medium ${result.win_rate >= 70 ? 'text-green-500' : result.win_rate >= 50 ? 'text-yellow-500' : 'text-red-500'}`}>
                          {result.win_rate}%
                        </span>
                      </div>
                      <div className="text-border">|</div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted-foreground">P&L:</span>
                        <span className={`font-bold ${result.total_pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                          {result.total_pnl_dollars >= 0 ? '+' : ''}${result.total_pnl_dollars.toFixed(0)}
                        </span>
                      </div>
                    </div>
                  </div>

                  {/* Go to Dashboard Button */}
                  {result.date_range && result.daily_results && result.daily_results.length > 0 ? (
                    <div className="flex gap-2">
                      <select
                        id="dashboard-date-select"
                        className="flex-1 bg-background border border-input rounded-md px-3 py-2 text-sm"
                        defaultValue={result.daily_results[0].date}
                      >
                        {result.daily_results.map((day) => (
                          <option key={day.date} value={day.date}>
                            {day.date} — {day.trades} trades, ${day.pnl_dollars >= 0 ? '+' : ''}{day.pnl_dollars}
                          </option>
                        ))}
                      </select>
                      <Button
                        onClick={() => {
                          const select = document.getElementById('dashboard-date-select') as HTMLSelectElement
                          const selectedDate = select.value
                          const dayResult = result.daily_results?.find(d => d.date === selectedDate)
                          enterHistoricalMode(selectedDate, selectedProfiles[0], dayResult?.pnl_dollars)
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
                        enterHistoricalMode(startDate, selectedProfiles[0], result.total_pnl_dollars)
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

          {/* Data Checks Tab */}
          {resultsTab === 'datacheck' && (() => {
            // Only show dates within the selected range
            const cachedInRange = getPreflightDatesInRange(startDate, endDate)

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
                {cachedInRange.length === 0 && !preflightLoading && (
                  <div className="flex items-center justify-center h-32 text-muted-foreground text-sm">
                    No data available. Click the refresh button above to check.
                  </div>
                )}

                {/* Dates in selected range */}
                {cachedInRange.length > 0 && (
                  <div className="space-y-2">
                    {cachedInRange.map(({ date, data }) => {
                      const noAlerts = data.trade_alerts.total === 0
                      return (
                        <div
                          key={date}
                          className={`p-3 rounded border text-sm ${
                            noAlerts
                              ? 'border-red-500/30 bg-red-500/5'
                              : 'border-blue-500/50 bg-blue-500/5'
                          }`}
                        >
                          <div className="mb-2">
                            <span className="font-medium">{date}</span>
                          </div>
                              <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-xs">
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
                                <div>
                                  <span className="text-muted-foreground">Prices: </span>
                                  <span className={data.prices?.total > 0 ? 'text-green-500' : 'text-red-500'}>
                                    {data.prices?.total ?? 0}
                                  </span>
                                  {data.prices?.by_type && Object.keys(data.prices.by_type).length > 0 && (
                                    <span className="text-muted-foreground ml-1">
                                      ({Object.entries(data.prices.by_type)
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
                )}

              </div>
            )
          })()}
        </div>
      </div>

    </div>
  )
}
