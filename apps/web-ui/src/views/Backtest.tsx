import { useState, useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'

interface AvailableDate {
  date: string
  signal_count: number
  price_snapshots: number
}

interface BacktestResult {
  date?: string
  date_range?: { start: string; end: string; days: number }
  params: any
  signals_found: number
  signals_skipped: number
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
  skipped_signals?: any[]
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
  const [availableDates, setAvailableDates] = useState<AvailableDate[]>([])
  const [selectedDate, setSelectedDate] = useState<string>('')
  const [dateRangeMode, setDateRangeMode] = useState<boolean>(true) // Default to date range
  const [startDate, setStartDate] = useState<string>('')
  const [endDate, setEndDate] = useState<string>('')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<BacktestResult | null>(null)
  const [multiModeResults, setMultiModeResults] = useState<Record<string, BacktestResult> | null>(null)
  const [selectedModeTab, setSelectedModeTab] = useState<string>('runner') // For multi-mode results tabs
  const [error, setError] = useState<string>('')

  // Configuration overrides
  const [modeSelection, setModeSelection] = useState<string>('all') // 'all', specific mode, or 'custom'
  const [mode, setMode] = useState<string>('runner')
  const [minConfidence, setMinConfidence] = useState<number>(75)

  // Mode settings (used when mode === 'custom')
  const [profitTarget, setProfitTarget] = useState<number | null>(null)
  const [stopLoss, setStopLoss] = useState<number>(30)
  const [breakevenEnabled, setBreakevenEnabled] = useState<boolean>(true)
  const [breakevenTrigger, setBreakevenTrigger] = useState<number>(25)
  const [breakevenLock, setBreakevenLock] = useState<number>(5)
  const [trailingEnabled, setTrailingEnabled] = useState<boolean>(false)
  const [trailingTrigger, setTrailingTrigger] = useState<number>(30)
  const [trailingDistance, setTrailingDistance] = useState<number>(15)
  const [timeDecayEnabled, setTimeDecayEnabled] = useState<boolean>(true)
  const [timeDecayStart, setTimeDecayStart] = useState<number>(30)
  const [timeDecayFinal, setTimeDecayFinal] = useState<number>(10)

  // Signal qualification overrides
  const [showQualification, setShowQualification] = useState(false)
  const [biasAligned, setBiasAligned] = useState<number>(10)
  const [biasOpposed, setBiasOpposed] = useState<number>(-15)
  const [nearSupport, setNearSupport] = useState<number>(15)
  const [nearResistance, setNearResistance] = useState<number>(15)
  const [intoSupport, setIntoSupport] = useState<number>(-20)
  const [intoResistance, setIntoResistance] = useState<number>(-20)
  const [confluenceBonus, setConfluenceBonus] = useState<number>(5)
  const [fvgBonus, setFvgBonus] = useState<number>(10)
  const [minQualificationBoost, setMinQualificationBoost] = useState<number>(0)


  // Custom signals
  const [useCustomSignals, setUseCustomSignals] = useState(false)
  const [customSignalsCsv, setCustomSignalsCsv] = useState('')

  // Mode configurations (matching config/trading.yml)
  const modeConfigs: Record<string, any> = {
    scalper: {
      profit_target_pct: 100,
      stop_loss_pct: 50,
      breakeven: { enabled: false, trigger_pct: 0, lock_pct: 0 },
      trailing: { enabled: false, trigger_pct: 0, trail_pct: 0 },
      time_decay: { enabled: false, start_minutes: 0, final_stop_pct: 0 }
    },
    runner: {
      profit_target_pct: null,
      stop_loss_pct: 30,
      breakeven: { enabled: true, trigger_pct: 25, lock_pct: 5 },
      trailing: { enabled: false, trigger_pct: 0, trail_pct: 0 },
      time_decay: { enabled: true, start_minutes: 30, final_stop_pct: 10 }
    },
    trailing: {
      profit_target_pct: null,
      stop_loss_pct: 30,
      breakeven: { enabled: true, trigger_pct: 20, lock_pct: 2 },
      trailing: { enabled: true, trigger_pct: 30, trail_pct: 15 },
      time_decay: { enabled: true, start_minutes: 30, final_stop_pct: 10 }
    },
    aggressive: {
      profit_target_pct: null,
      stop_loss_pct: 20,
      breakeven: { enabled: true, trigger_pct: 15, lock_pct: 5 },
      trailing: { enabled: true, trigger_pct: 25, trail_pct: 10 },
      time_decay: { enabled: true, start_minutes: 45, final_stop_pct: 5 }
    }
  }

  // Load mode settings when mode changes
  const loadModeSettings = (modeName: string) => {
    if (modeName === 'custom' || modeName === 'all') return

    const config = modeConfigs[modeName]
    if (config) {
      setProfitTarget(config.profit_target_pct)
      setStopLoss(config.stop_loss_pct)
      setBreakevenEnabled(config.breakeven.enabled)
      setBreakevenTrigger(config.breakeven.trigger_pct)
      setBreakevenLock(config.breakeven.lock_pct)
      setTrailingEnabled(config.trailing.enabled)
      setTrailingTrigger(config.trailing.trigger_pct)
      setTrailingDistance(config.trailing.trail_pct)
      setTimeDecayEnabled(config.time_decay.enabled)
      setTimeDecayStart(config.time_decay.start_minutes)
      setTimeDecayFinal(config.time_decay.final_stop_pct)
    }
  }

  // Load available dates on mount
  useEffect(() => {
    loadAvailableDates()
    // Load default runner mode settings on mount
    loadModeSettings('runner')
  }, [])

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

    setLoading(true)
    setError('')
    setResult(null)
    setMultiModeResults(null)

    try {
      // If "All Modes" selected, run backtest for each mode
      if (modeSelection === 'all') {
        const modes = ['scalper', 'runner', 'trailing', 'aggressive']
        const results: Record<string, BacktestResult> = {}

        // Run all modes in parallel
        await Promise.all(
          modes.map(async (modeName) => {
            console.log(`[Backtest] Running mode: ${modeName}`)
            const requestBody: any = {
              mode: modeName,
              enrichment: {
                min_confidence: minConfidence
              }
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

            // Add signal qualification overrides
            // Note: config key is still 'enrichment' for backwards compatibility
            if (showQualification) {
              requestBody.enrichment = {
                bias_adjustment: {
                  aligned: biasAligned,
                  opposed: biasOpposed
                },
                proximity: {
                  near_support: nearSupport,
                  near_resistance: nearResistance,
                  into_support: intoSupport,
                  into_resistance: intoResistance
                },
                confluence: {
                  bonus_per_level: confluenceBonus
                },
                fvg: {
                  in_zone_bonus: fvgBonus
                },
                min_qualification_boost: minQualificationBoost
              }
            }

            const response = await fetch('/api/backtest', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(requestBody)
            })

            const data = await response.json()
            console.log(`[Backtest] ${modeName} result:`, {
              pnl: data.total_pnl_dollars,
              winRate: data.win_rate,
              trades: data.trades,
              mode: data.params?.mode
            })
            if (!data.error) {
              results[modeName] = data
            }
          })
        )

        setMultiModeResults(results)
      } else {
        // Single mode backtest (existing logic)
        const requestBody: any = {
          mode,
          enrichment: {
            min_confidence: minConfidence
          }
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

        // Add custom mode settings if mode is 'custom'
        if (mode === 'custom') {
          if (profitTarget !== null) requestBody.profit_target_pct = profitTarget
          requestBody.stop_loss_pct = stopLoss

          requestBody.breakeven = {
            enabled: breakevenEnabled,
            trigger_pct: breakevenTrigger,
            lock_pct: breakevenLock
          }

          requestBody.trailing = {
            enabled: trailingEnabled,
            trigger_pct: trailingTrigger,
            trail_pct: trailingDistance
          }

          requestBody.time_decay = {
            enabled: timeDecayEnabled,
            start_minutes: timeDecayStart,
            final_stop_pct: timeDecayFinal
          }
        }

        // Add signal qualification overrides
        // Note: config key is still 'enrichment' for backwards compatibility
        if (showQualification) {
          requestBody.enrichment = {
            bias_adjustment: {
              aligned: biasAligned,
              opposed: biasOpposed
            },
            proximity: {
              near_support: nearSupport,
              near_resistance: nearResistance,
              into_support: intoSupport,
              into_resistance: intoResistance
            },
            confluence: {
              bonus_per_level: confluenceBonus
            },
            fvg: {
              in_zone_bonus: fvgBonus
            },
            min_qualification_boost: minQualificationBoost
          }
        }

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
    } catch (err: any) {
      console.error('Backtest failed:', err)
      setError(err.message || 'Backtest failed')
    } finally {
      setLoading(false)
    }
  }

  const selectedDateInfo = availableDates.find(d => d.date === selectedDate)

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-3xl font-bold">Backtest</h2>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Left Panel - Input */}
        <div className="lg:col-span-1">
          <Card>
            <CardHeader>
              <CardTitle>Configuration</CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Date Selection Mode Toggle */}
              <div>
                <label className="text-sm font-medium mb-2 block">Date Selection</label>
                <div className="flex gap-2 mb-3">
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
                          })} ({date.signal_count} signals)
                        </option>
                      ))}
                    </select>
                    {selectedDateInfo && (
                      <div className="mt-2 text-xs text-muted-foreground">
                        ✅ {selectedDateInfo.signal_count} signals, {selectedDateInfo.price_snapshots} price points
                      </div>
                    )}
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
              </div>

              {/* Mode Selection */}
              <div>
                <label className="text-sm font-medium mb-2 block">Trading Mode</label>
                <select
                  value={modeSelection}
                  onChange={(e) => {
                    const newMode = e.target.value
                    setModeSelection(newMode)
                    if (newMode !== 'all') {
                      setMode(newMode)
                      loadModeSettings(newMode)
                    }
                  }}
                  className="w-full p-2 border rounded bg-background text-sm"
                  disabled={loading}
                >
                  <option value="all">All Modes (compare all)</option>
                  <option value="scalper">Scalper</option>
                  <option value="runner">Runner</option>
                  <option value="trailing">Trailing</option>
                  <option value="aggressive">Aggressive</option>
                  <option value="custom">Custom</option>
                </select>
              </div>

              {/* Min Confidence */}
              <div>
                <label className="text-sm font-medium mb-2 block">Min Confidence: {minConfidence}%</label>
                <input
                  type="range"
                  min="50"
                  max="100"
                  step="5"
                  value={minConfidence}
                  onChange={(e) => setMinConfidence(Number(e.target.value))}
                  className="w-full"
                  disabled={loading}
                />
                <div className="flex justify-between text-xs text-muted-foreground mt-1">
                  <span>50%</span>
                  <span>75%</span>
                  <span>100%</span>
                </div>
              </div>

              {/* Mode Settings (shown for single mode selection, not for "All Modes") */}
              {modeSelection !== 'all' && (
                <div className="border-t pt-4">
                  <div className="text-sm font-medium mb-3">
                    Mode Settings {modeSelection === 'custom' ? '(editable)' : '(from config)'}
                  </div>
                  <div className="space-y-3 pl-4 border-l-2 border-border">
                    {/* Profit Target & Stop Loss */}
                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="text-xs mb-1 block">Profit Target %</label>
                        <input
                          type="number"
                          value={profitTarget ?? ''}
                          onChange={(e) => setProfitTarget(e.target.value ? Number(e.target.value) : null)}
                          placeholder="None (runner)"
                          className={`w-full p-2 border rounded text-sm ${
                            modeSelection === 'custom'
                              ? 'bg-background'
                              : 'bg-muted text-muted-foreground cursor-not-allowed'
                          }`}
                          disabled={loading || modeSelection !== 'custom'}
                        />
                      </div>
                      <div>
                        <label className="text-xs mb-1 block">Stop Loss %</label>
                        <input
                          type="number"
                          value={stopLoss}
                          onChange={(e) => setStopLoss(Number(e.target.value))}
                          className={`w-full p-2 border rounded text-sm ${
                            modeSelection === 'custom'
                              ? 'bg-background'
                              : 'bg-muted text-muted-foreground cursor-not-allowed'
                          }`}
                          disabled={loading || modeSelection !== 'custom'}
                        />
                      </div>
                    </div>

                    {/* Breakeven */}
                    <div className="space-y-2">
                      <div className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={breakevenEnabled}
                          onChange={(e) => setBreakevenEnabled(e.target.checked)}
                          disabled={loading || modeSelection !== 'custom'}
                          className="cursor-pointer disabled:cursor-not-allowed"
                        />
                        <label className="text-xs font-semibold">Breakeven</label>
                      </div>
                      {breakevenEnabled && (
                        <div className="grid grid-cols-2 gap-2 ml-5">
                          <div>
                            <label className="text-xs mb-1 block">Trigger %</label>
                            <input
                              type="number"
                              value={breakevenTrigger}
                              onChange={(e) => setBreakevenTrigger(Number(e.target.value))}
                              className={`w-full p-1.5 border rounded text-xs ${
                                modeSelection === 'custom'
                                  ? 'bg-background'
                                  : 'bg-muted text-muted-foreground cursor-not-allowed'
                              }`}
                              disabled={loading || modeSelection !== 'custom'}
                            />
                          </div>
                          <div>
                            <label className="text-xs mb-1 block">Lock %</label>
                            <input
                              type="number"
                              value={breakevenLock}
                              onChange={(e) => setBreakevenLock(Number(e.target.value))}
                              className={`w-full p-1.5 border rounded text-xs ${
                                modeSelection === 'custom'
                                  ? 'bg-background'
                                  : 'bg-muted text-muted-foreground cursor-not-allowed'
                              }`}
                              disabled={loading || modeSelection !== 'custom'}
                            />
                          </div>
                        </div>
                      )}
                    </div>

                    {/* Trailing */}
                    <div className="space-y-2">
                      <div className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={trailingEnabled}
                          onChange={(e) => setTrailingEnabled(e.target.checked)}
                          disabled={loading || modeSelection !== 'custom'}
                          className="cursor-pointer disabled:cursor-not-allowed"
                        />
                        <label className="text-xs font-semibold">Trailing Stop</label>
                      </div>
                      {trailingEnabled && (
                        <div className="grid grid-cols-2 gap-2 ml-5">
                          <div>
                            <label className="text-xs mb-1 block">Trigger %</label>
                            <input
                              type="number"
                              value={trailingTrigger}
                              onChange={(e) => setTrailingTrigger(Number(e.target.value))}
                              className={`w-full p-1.5 border rounded text-xs ${
                                modeSelection === 'custom'
                                  ? 'bg-background'
                                  : 'bg-muted text-muted-foreground cursor-not-allowed'
                              }`}
                              disabled={loading || modeSelection !== 'custom'}
                            />
                          </div>
                          <div>
                            <label className="text-xs mb-1 block">Trail %</label>
                            <input
                              type="number"
                              value={trailingDistance}
                              onChange={(e) => setTrailingDistance(Number(e.target.value))}
                              className={`w-full p-1.5 border rounded text-xs ${
                                modeSelection === 'custom'
                                  ? 'bg-background'
                                  : 'bg-muted text-muted-foreground cursor-not-allowed'
                              }`}
                              disabled={loading || modeSelection !== 'custom'}
                            />
                          </div>
                        </div>
                      )}
                    </div>

                    {/* Time Decay */}
                    <div className="space-y-2">
                      <div className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={timeDecayEnabled}
                          onChange={(e) => setTimeDecayEnabled(e.target.checked)}
                          disabled={loading || modeSelection !== 'custom'}
                          className="cursor-pointer disabled:cursor-not-allowed"
                        />
                        <label className="text-xs font-semibold">Time Decay Guard</label>
                      </div>
                      {timeDecayEnabled && (
                        <div className="grid grid-cols-2 gap-2 ml-5">
                          <div>
                            <label className="text-xs mb-1 block">Start (min before close)</label>
                            <input
                              type="number"
                              value={timeDecayStart}
                              onChange={(e) => setTimeDecayStart(Number(e.target.value))}
                              className={`w-full p-1.5 border rounded text-xs ${
                                modeSelection === 'custom'
                                  ? 'bg-background'
                                  : 'bg-muted text-muted-foreground cursor-not-allowed'
                              }`}
                              disabled={loading || modeSelection !== 'custom'}
                            />
                          </div>
                          <div>
                            <label className="text-xs mb-1 block">Final Stop %</label>
                            <input
                              type="number"
                              value={timeDecayFinal}
                              onChange={(e) => setTimeDecayFinal(Number(e.target.value))}
                              className={`w-full p-1.5 border rounded text-xs ${
                                modeSelection === 'custom'
                                  ? 'bg-background'
                                  : 'bg-muted text-muted-foreground cursor-not-allowed'
                              }`}
                              disabled={loading || modeSelection !== 'custom'}
                            />
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              )}

              {/* Signal Qualification Settings Toggle */}
              <div className="border-t pt-4">
                <button
                  onClick={() => setShowQualification(!showQualification)}
                  className="text-sm text-blue-500 hover:text-blue-600 mb-2"
                  disabled={loading}
                >
                  {showQualification ? '▼' : '▶'} Signal Qualification Settings
                </button>

                {showQualification && (
                  <div className="space-y-3 pl-4 border-l-2 border-border">
                    {/* Bias Adjustment */}
                    <div className="space-y-2">
                      <div className="text-xs font-semibold text-muted-foreground">Bias Alignment</div>
                      <div className="grid grid-cols-2 gap-2">
                        <div>
                          <label className="text-xs mb-1 block">Aligned Boost</label>
                          <input
                            type="number"
                            value={biasAligned}
                            onChange={(e) => setBiasAligned(Number(e.target.value))}
                            className="w-full p-1.5 border rounded bg-background text-xs"
                            disabled={loading}
                          />
                        </div>
                        <div>
                          <label className="text-xs mb-1 block">Opposed Penalty</label>
                          <input
                            type="number"
                            value={biasOpposed}
                            onChange={(e) => setBiasOpposed(Number(e.target.value))}
                            className="w-full p-1.5 border rounded bg-background text-xs"
                            disabled={loading}
                          />
                        </div>
                      </div>
                    </div>

                    {/* Proximity */}
                    <div className="space-y-2">
                      <div className="text-xs font-semibold text-muted-foreground">Level Proximity</div>
                      <div className="grid grid-cols-2 gap-2">
                        <div>
                          <label className="text-xs mb-1 block">Near Support</label>
                          <input
                            type="number"
                            value={nearSupport}
                            onChange={(e) => setNearSupport(Number(e.target.value))}
                            className="w-full p-1.5 border rounded bg-background text-xs"
                            disabled={loading}
                          />
                        </div>
                        <div>
                          <label className="text-xs mb-1 block">Near Resistance</label>
                          <input
                            type="number"
                            value={nearResistance}
                            onChange={(e) => setNearResistance(Number(e.target.value))}
                            className="w-full p-1.5 border rounded bg-background text-xs"
                            disabled={loading}
                          />
                        </div>
                        <div>
                          <label className="text-xs mb-1 block">Into Support</label>
                          <input
                            type="number"
                            value={intoSupport}
                            onChange={(e) => setIntoSupport(Number(e.target.value))}
                            className="w-full p-1.5 border rounded bg-background text-xs"
                            disabled={loading}
                          />
                        </div>
                        <div>
                          <label className="text-xs mb-1 block">Into Resistance</label>
                          <input
                            type="number"
                            value={intoResistance}
                            onChange={(e) => setIntoResistance(Number(e.target.value))}
                            className="w-full p-1.5 border rounded bg-background text-xs"
                            disabled={loading}
                          />
                        </div>
                      </div>
                    </div>

                    {/* Other Bonuses */}
                    <div className="space-y-2">
                      <div className="text-xs font-semibold text-muted-foreground">Other Adjustments</div>
                      <div className="grid grid-cols-2 gap-2">
                        <div>
                          <label className="text-xs mb-1 block">Confluence Bonus</label>
                          <input
                            type="number"
                            value={confluenceBonus}
                            onChange={(e) => setConfluenceBonus(Number(e.target.value))}
                            className="w-full p-1.5 border rounded bg-background text-xs"
                            disabled={loading}
                          />
                        </div>
                        <div>
                          <label className="text-xs mb-1 block">FVG Zone Bonus</label>
                          <input
                            type="number"
                            value={fvgBonus}
                            onChange={(e) => setFvgBonus(Number(e.target.value))}
                            className="w-full p-1.5 border rounded bg-background text-xs"
                            disabled={loading}
                          />
                        </div>
                      </div>
                    </div>

                    {/* Minimum Qualification Boost Filter */}
                    <div className="space-y-2 border-t pt-2">
                      <div className="text-xs font-semibold text-muted-foreground">Filtering</div>
                      <div>
                        <label className="text-xs mb-1 block">Min Total Qualification Boost</label>
                        <div className="flex items-center gap-2">
                          <input
                            type="range"
                            min="0"
                            max="30"
                            step="5"
                            value={minQualificationBoost}
                            onChange={(e) => setMinQualificationBoost(Number(e.target.value))}
                            className="flex-1"
                            disabled={loading}
                          />
                          <span className="text-xs font-mono w-8">{minQualificationBoost}</span>
                        </div>
                        <div className="text-xs text-muted-foreground mt-1">
                          Skip trades with less than +{minQualificationBoost} total boost
                        </div>
                      </div>
                    </div>
                  </div>
                )}
              </div>

              {/* Custom Signals */}
              <div className="border-t pt-4">
                <div className="flex items-center gap-2 mb-2">
                  <input
                    type="checkbox"
                    id="useCustomSignals"
                    checked={useCustomSignals}
                    onChange={(e) => setUseCustomSignals(e.target.checked)}
                    disabled={loading}
                    className="w-4 h-4"
                  />
                  <label htmlFor="useCustomSignals" className="text-sm font-medium cursor-pointer">
                    Use Custom Signals (from TradingView replay)
                  </label>
                </div>

                {useCustomSignals && (
                  <div>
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

              {/* Run Button */}
              <Button
                onClick={runBacktest}
                disabled={loading || !selectedDate}
                className="w-full"
                size="lg"
              >
                {loading ? 'Running Backtest...' : '🚀 Run Backtest'}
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
          {loading && (
            <Card>
              <CardContent className="flex items-center justify-center h-64">
                <div className="text-center">
                  <div className="text-lg font-semibold mb-2">Running backtest...</div>
                  <div className="text-sm text-muted-foreground">
                    Processing signals and calculating results ⏳
                  </div>
                </div>
              </CardContent>
            </Card>
          )}

          {!loading && !result && !multiModeResults && (
            <Card>
              <CardContent className="flex items-center justify-center h-64">
                <div className="text-center text-muted-foreground">
                  <div className="text-lg mb-2">No results yet</div>
                  <div className="text-sm">Select dates and run a backtest to see results</div>
                </div>
              </CardContent>
            </Card>
          )}

          {/* Multi-Mode Results (All Modes comparison) */}
          {!loading && multiModeResults && (
            <div className="space-y-6">
              {/* Mode Tabs */}
              <Card>
                <CardHeader>
                  <CardTitle>Mode Comparison</CardTitle>
                </CardHeader>
                <CardContent>
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                    {Object.entries(multiModeResults)
                      .sort(([, a], [, b]) => b.total_pnl_dollars - a.total_pnl_dollars)
                      .map(([modeName, mr]) => (
                        <button
                          key={modeName}
                          onClick={() => setSelectedModeTab(modeName)}
                          className={`p-3 rounded-lg border-2 transition-all cursor-pointer ${
                            selectedModeTab === modeName
                              ? 'border-blue-500 bg-blue-500/20 shadow-lg'
                              : 'border-border hover:border-blue-500/50 hover:bg-blue-500/5 hover:shadow-md'
                          }`}
                        >
                          <div className="font-semibold capitalize mb-1">{modeName}</div>
                          <div className={`text-2xl font-bold ${mr.total_pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                            {mr.total_pnl_dollars >= 0 ? '+' : ''}${mr.total_pnl_dollars.toFixed(0)}
                          </div>
                          <div className="text-sm text-muted-foreground">{mr.win_rate}% WR • {mr.trades} trades</div>
                        </button>
                      ))}
                  </div>
                  <div className="text-xs text-muted-foreground mt-2 text-center">
                    Click a mode to see detailed breakdown below
                  </div>
                </CardContent>
              </Card>

              {/* Selected Mode Detailed Results */}
              {multiModeResults[selectedModeTab] && (() => {
                const modeResult = multiModeResults[selectedModeTab]
                return (
                  <>
                    {/* Tag Analysis */}
                    {modeResult.tag_analysis && Object.keys(modeResult.tag_analysis).length > 0 && (
                      <Card>
                        <CardHeader>
                          <CardTitle>Tag Performance Analysis</CardTitle>
                        </CardHeader>
                        <CardContent>
                          <div className="space-y-2">
                            {Object.entries(modeResult.tag_analysis)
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

          {/* Single Mode Results */}
          {!loading && result && !multiModeResults && (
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
                      {result.signals_found} signals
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
                    <div className="grid grid-cols-2 md:grid-cols-5 gap-4 text-sm">
                      <div>
                        <div className="text-muted-foreground">Mode</div>
                        <div className="font-semibold capitalize">{result.params.mode}</div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">Profit Target</div>
                        <div className="font-semibold">
                          {result.params.profit_target_pct !== null ? `${result.params.profit_target_pct}%` : 'None'}
                        </div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">Stop Loss</div>
                        <div className="font-semibold">{result.params.stop_loss_pct}%</div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">Max Open</div>
                        <div className="font-semibold">{result.params.max_open_trades}</div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">Qualification</div>
                        <div className="font-semibold">
                          {result.params.enrichment?.enabled ? (
                            <span className="text-green-500">Min {result.params.enrichment.min_confidence}%</span>
                          ) : (
                            <span className="text-muted-foreground">Disabled</span>
                          )}
                        </div>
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
        </div>
      </div>
    </div>
  )
}
