import { useState, useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { api } from '@/api/client'

interface AvailableDate {
  date: string
  signal_count: number
  price_snapshots: number
}

interface BacktestResult {
  date: string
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
  trade_log?: string[]
  trades_detail?: any[]
  skipped_signals?: any[]
}

export function Backtest() {
  const [availableDates, setAvailableDates] = useState<AvailableDate[]>([])
  const [selectedDate, setSelectedDate] = useState<string>('')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<BacktestResult | null>(null)
  const [error, setError] = useState<string>('')

  // Load available dates on mount
  useEffect(() => {
    loadAvailableDates()
  }, [])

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
    if (!selectedDate) {
      setError('Please select a date')
      return
    }

    setLoading(true)
    setError('')
    setResult(null)

    try {
      const response = await fetch('/api/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ date: selectedDate })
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
              {/* Date Picker */}
              <div>
                <label className="text-sm font-medium mb-2 block">Backtest Date</label>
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

          {!loading && !result && (
            <Card>
              <CardContent className="flex items-center justify-center h-64">
                <div className="text-center text-muted-foreground">
                  <div className="text-lg mb-2">No results yet</div>
                  <div className="text-sm">Select a date and run a backtest to see results</div>
                </div>
              </CardContent>
            </Card>
          )}

          {!loading && result && (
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

              {/* Trade Timeline */}
              <Card>
                <CardHeader>
                  <CardTitle>Trade Timeline</CardTitle>
                </CardHeader>
                <CardContent>
                  {result.trade_log && result.trade_log.length > 0 ? (
                    <div className="space-y-1 max-h-96 overflow-y-auto font-mono text-sm">
                      {result.trade_log.map((log, idx) => (
                        <div key={idx} className="py-1 border-b border-border/30 last:border-0">
                          {log}
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="text-muted-foreground text-sm">No trade log available</div>
                  )}
                </CardContent>
              </Card>

              {/* Tag Analysis */}
              {result.tag_analysis && Object.keys(result.tag_analysis).length > 0 && (
                <Card>
                  <CardHeader>
                    <CardTitle>🏆 Tag Performance Analysis</CardTitle>
                  </CardHeader>
                  <CardContent>
                    <div className="space-y-2">
                      {Object.entries(result.tag_analysis)
                        .sort(([, a], [, b]) => b.total_pnl - a.total_pnl)
                        .map(([tag, stats]) => {
                          const winRate = stats.count > 0 ? (stats.wins / stats.count) * 100 : 0
                          return (
                            <div key={tag} className="flex items-center justify-between p-2 bg-muted/30 rounded">
                              <div className="flex-1">
                                <div className="font-medium text-sm">{tag}</div>
                                <div className="text-xs text-muted-foreground">
                                  {stats.count} trades • {stats.wins}/{stats.count} wins ({winRate.toFixed(0)}%)
                                </div>
                              </div>
                              <div className={`font-bold ${stats.total_pnl >= 0 ? 'text-green-500' : 'text-red-500'}`}>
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
