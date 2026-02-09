import { api } from '@/api/client'
import type { Position } from '@/api/types'
import { PendingOrderCard } from '@/components/trading/PendingOrderCard'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { PositionCard } from '@/components/trading/PositionCard'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { type PendingOrder, usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { ALERT_TYPE_MAP, getAlertTypeColor } from '@/utils/alertTypes'
import { formatExitReason, getExitReasonColor } from '@/utils/exitReasons'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip as ChartTooltip,
  XAxis,
  YAxis,
} from 'recharts'

// Shared stats interface - same data for today and historical
interface TradeStats {
  total_trades: number
  wins: number
  losses: number
  win_rate: number
  total_pnl_dollars: number
  total_points: number
  exit_breakdown: Record<string, number>
}

interface DashboardProps {
  onEditPendingOrder?: (order: PendingOrder) => void
}

export function Dashboard({ onEditPendingOrder }: DashboardProps) {
  const { openPositions, closedPositions, pendingOrders, summary, loading, fetchAll } =
    usePositionsStore()
  const { globalDate, isGlobalDateToday } = useSystemStore()
  const [showCloseAllConfirm, setShowCloseAllConfirm] = useState(false)
  const [closingAll, setClosingAll] = useState(false)

  // Unified stats - used for both today and historical (same format)
  const [stats, setStats] = useState<TradeStats | null>(null)
  const [statsLoading, setStatsLoading] = useState(false)

  // Equity metrics from backtest run (peak P&L, max drawdown, curve)
  const [equityMetrics, setEquityMetrics] = useState<
    {
      max_profit: number
      max_drawdown: number
      curve: [number, number][]
    } | null
  >(null)

  // Historical positions (for the positions grid when viewing past dates)
  const [historicalPositions, setHistoricalPositions] = useState<Position[]>([])

  // Track the current request to prevent race conditions when switching dates quickly
  const abortControllerRef = useRef<AbortController | null>(null)

  const isToday = isGlobalDateToday()

  // Fetch stats and positions for any date (unified approach)
  const fetchData = useCallback(async () => {
    // Cancel any in-flight request
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
    }

    // Create new abort controller for this request
    const abortController = new AbortController()
    abortControllerRef.current = abortController

    setStatsLoading(true)
    try {
      if (isToday) {
        // For today: fetch positions from store + stats from API
        fetchAll()
        const statsData = await api.getTradeStats()
        if (abortController.signal.aborted) return
        setStats(statsData)
        setHistoricalPositions([])

        // Fetch equity metrics from backtest run if one covers today
        if (statsData.backtest_run_id) {
          try {
            const todayStr = globalDate
            const run = await api.getBacktestRun(statsData.backtest_run_id)
            if (abortController.signal.aborted) return
            const dayMetrics = run.equity_metrics?.[todayStr]
            if (dayMetrics) {
              setEquityMetrics({
                max_profit: dayMetrics.max_profit,
                max_drawdown: dayMetrics.max_drawdown,
                curve: dayMetrics.curve || [],
              })
            } else {
              setEquityMetrics(null)
            }
          } catch {
            setEquityMetrics(null)
          }
        } else {
          setEquityMetrics(null)
        }
      } else {
        // For historical: fetch both positions and stats from API
        const [positions, statsData] = await Promise.all([
          api.getHistoricalPositions(globalDate),
          api.getTradeStats(globalDate),
        ])

        if (abortController.signal.aborted) return

        setHistoricalPositions(positions)
        setStats(statsData)

        // Fetch equity metrics from backtest run if positions have a backtest_run_id
        const btPosition = positions.find(p => p.backtest_run_id)
        if (btPosition?.backtest_run_id) {
          try {
            const run = await api.getBacktestRun(btPosition.backtest_run_id)
            if (abortController.signal.aborted) return
            const dayMetrics = run.equity_metrics?.[globalDate]
            if (dayMetrics) {
              setEquityMetrics({
                max_profit: dayMetrics.max_profit,
                max_drawdown: dayMetrics.max_drawdown,
                curve: dayMetrics.curve || [],
              })
            } else {
              setEquityMetrics(null)
            }
          } catch {
            setEquityMetrics(null)
          }
        } else {
          setEquityMetrics(null)
        }
      }
    } catch (error) {
      if (abortController.signal.aborted) return
      console.error('Failed to fetch data:', error)
      setHistoricalPositions([])
      setStats(null)
    } finally {
      if (!abortController.signal.aborted) {
        setStatsLoading(false)
      }
    }
  }, [globalDate, isToday, fetchAll])

  useEffect(() => {
    fetchData()

    // Cleanup: abort any pending request on unmount or when dependencies change
    return () => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort()
      }
    }
  }, [fetchData])

  // Re-fetch stats when positions change (for today only)
  // This ensures stats update when trades open/close via WebSocket
  const openCount = openPositions.length
  const closedCount = closedPositions.length
  useEffect(() => {
    if (!isToday) return
    // Skip initial render (fetchData already handles that)
    if (stats === null) return

    // Re-fetch stats when position counts change
    const refetchStats = async () => {
      try {
        const statsData = await api.getTradeStats()
        setStats(statsData)
      } catch (error) {
        console.error('Failed to refresh stats:', error)
      }
    }
    refetchStats()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- stats is intentionally excluded to prevent infinite loop
  }, [isToday, openCount, closedCount])

  const handleCloseAll = async () => {
    setClosingAll(true)
    try {
      await api.closeAllTrades()
      fetchAll()
    } catch (error) {
      console.error('Failed to close all trades:', error)
    } finally {
      setClosingAll(false)
    }
  }

  // Transform equity curve for Recharts (must be before early return)
  const equityCurveData = useMemo(() => {
    if (!equityMetrics?.curve || equityMetrics.curve.length === 0) return []
    return equityMetrics.curve.map(([ts, equity]) => ({
      ts,
      time: new Date(ts).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' }),
      equity: Math.round(equity * 100) / 100,
    }))
  }, [equityMetrics])

  // Loading state
  const isLoading = isToday
    ? (loading && openPositions.length === 0 && closedPositions.length === 0) || statsLoading
    : statsLoading

  if (isLoading) {
    return (
      <div className='flex items-center justify-center h-64'>
        <p className='text-muted-foreground'>Loading positions...</p>
      </div>
    )
  }

  // Calculate breakevens from wins/losses/total (breakevens = total - wins - losses)
  const breakevens = stats ? stats.total_trades - stats.wins - stats.losses : 0

  // Positions to display
  const displayedClosedPositions = isToday ? closedPositions : historicalPositions

  return (
    <div className='space-y-6'>
      {/* Stats Row - Consistent format for today and historical */}
      <div className={`grid gap-4 ${equityMetrics ? 'md:grid-cols-7' : 'md:grid-cols-5'}`}>
        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Total Trades</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold'>
              {stats?.total_trades ?? 0}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Win / Loss / BE</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold'>
              <span className='text-green-500'>{stats?.wins ?? 0}</span>
              {' / '}
              <span className='text-red-500'>{stats?.losses ?? 0}</span>
              {' / '}
              <span className='text-blue-500'>{breakevens}</span>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Total Points</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold'>
              {/* Use positions store summary for today (real-time via WebSocket), stats for historical */}
              {isToday && summary?.total_points !== undefined && (
                <span className={summary.total_points >= 0 ? 'text-green-500' : 'text-red-500'}>
                  {summary.total_points >= 0 ? '+' : ''}
                  {summary.total_points.toFixed(2)}
                </span>
              )}
              {!isToday && stats && (
                <span className={stats.total_points >= 0 ? 'text-green-500' : 'text-red-500'}>
                  {stats.total_points >= 0 ? '+' : ''}
                  {stats.total_points.toFixed(2)}
                </span>
              )}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Total P&L</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold'>
              {/* Use positions store summary for today (real-time via WebSocket), stats for historical */}
              {isToday && summary && (
                <PnLDisplay value={summary.total_pnl_dollars} type='currency' />
              )}
              {!isToday && stats && <PnLDisplay value={stats.total_pnl_dollars} type='currency' />}
            </div>
          </CardContent>
        </Card>

        {equityMetrics && equityMetrics.max_profit > 0 && (
          <Card>
            <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
              <CardTitle className='text-sm font-medium'>Peak P&L</CardTitle>
            </CardHeader>
            <CardContent>
              <div className='text-2xl font-bold text-green-500'>
                +${equityMetrics.max_profit.toFixed(0)}
              </div>
            </CardContent>
          </Card>
        )}

        {equityMetrics && equityMetrics.max_drawdown < 0 && (
          <Card>
            <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
              <CardTitle className='text-sm font-medium'>Max Drawdown</CardTitle>
            </CardHeader>
            <CardContent>
              <div className='text-2xl font-bold text-red-500'>
                ${equityMetrics.max_drawdown.toFixed(0)}
              </div>
            </CardContent>
          </Card>
        )}

        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Win Rate</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold'>
              {stats ? `${stats.win_rate.toFixed(0)}%` : '0%'}
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Trade Alert Types + Exit Breakdown - combined card */}
      {(openPositions.length > 0 || displayedClosedPositions.length > 0
        || (stats?.exit_breakdown && Object.keys(stats.exit_breakdown).length > 0)) && (
        <Card>
          <CardContent className='py-4 space-y-3'>
            {/* Trade Alert Types */}
            {(openPositions.length > 0 || displayedClosedPositions.length > 0) && (() => {
              const typeCounts: Record<string, number> = {}
              for (const pos of [...openPositions, ...displayedClosedPositions]) {
                const source = pos.alert_source || 'Manual'
                typeCounts[source] = (typeCounts[source] || 0) + 1
              }
              return Object.keys(typeCounts).length > 0 && (
                <div className='flex flex-wrap items-center gap-x-6 gap-y-2'>
                  <span className='font-semibold'>Trade Alert Types</span>
                  {Object.entries(typeCounts)
                    .sort(([, a], [, b]) => b - a)
                    .map(([source, count]) => {
                      const info = ALERT_TYPE_MAP[source.toUpperCase()]
                      const icon = info?.icon ?? '📢'
                      return (
                        <span key={source} className={getAlertTypeColor(source)}>
                          {icon} {source}: {count}
                        </span>
                      )
                    })}
                </div>
              )
            })()}
            {/* Exit Breakdown */}
            {stats?.exit_breakdown && Object.keys(stats.exit_breakdown).length > 0 && (
              <div className='flex flex-wrap items-center gap-x-6 gap-y-2'>
                <span className='font-semibold'>Exit Breakdown</span>
                {Object.entries(stats.exit_breakdown)
                  .sort(([, a], [, b]) => b - a)
                  .map(([reason, count]) => (
                    <span key={reason} className={getExitReasonColor(reason)}>
                      {formatExitReason(reason)}: {count}
                    </span>
                  ))}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Equity Curve Chart - show when curve data available */}
      {equityMetrics?.curve && equityMetrics.curve.length > 0 && (
        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Equity Curve</CardTitle>
          </CardHeader>
          <CardContent>
            <ResponsiveContainer width='100%' height={250}>
              <AreaChart data={equityCurveData}>
                <CartesianGrid strokeDasharray='3 3' stroke='#374151' />
                <XAxis
                  dataKey='time'
                  stroke='#9CA3AF'
                  style={{ fontSize: '11px' }}
                  interval='preserveStartEnd'
                />
                <YAxis
                  stroke='#9CA3AF'
                  style={{ fontSize: '11px' }}
                  tickFormatter={(v: number) => `$${v}`}
                />
                <ChartTooltip
                  contentStyle={{
                    backgroundColor: '#1F2937',
                    border: '1px solid #374151',
                    borderRadius: '6px',
                    color: '#F3F4F6',
                  }}
                  labelStyle={{ color: '#9CA3AF', marginBottom: '4px' }}
                  labelFormatter={(_label, payload) => {
                    const ts = payload?.[0]?.payload?.ts
                    if (ts) {
                      return new Date(ts).toLocaleTimeString('en-US', {
                        hour: 'numeric',
                        minute: '2-digit',
                        second: '2-digit',
                      })
                    }
                    return _label
                  }}
                  formatter={(value: number) => [`$${value.toFixed(2)}`, 'Equity']}
                />
                <ReferenceLine y={0} stroke='#6B7280' strokeDasharray='3 3' />
                <defs>
                  <linearGradient id='equityGradient' x1='0' y1='0' x2='0' y2='1'>
                    <stop offset='5%' stopColor='#3B82F6' stopOpacity={0.3} />
                    <stop offset='95%' stopColor='#3B82F6' stopOpacity={0} />
                  </linearGradient>
                </defs>
                <Area
                  type='monotone'
                  dataKey='equity'
                  stroke='#3B82F6'
                  strokeWidth={2}
                  fill='url(#equityGradient)'
                />
              </AreaChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
      )}

      {/* Pending Orders Grid - only show for today */}
      {isToday && (
        <div>
          <h2 className='text-2xl font-bold mb-4'>Pending Orders</h2>
          {pendingOrders.length === 0
            ? (
              <Card>
                <CardContent className='flex items-center justify-center !p-3'>
                  <p className='text-muted-foreground'>No pending orders</p>
                </CardContent>
              </Card>
            )
            : (
              <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
                {pendingOrders.map((order) => (
                  <PendingOrderCard
                    key={order.id}
                    order={order}
                    onCancel={fetchAll}
                    onEdit={onEditPendingOrder}
                  />
                ))}
              </div>
            )}
        </div>
      )}

      {/* Open Positions Grid - only show for today */}
      {isToday && (
        <div>
          <div className='flex items-center justify-between mb-4'>
            <h2 className='text-2xl font-bold'>Open Positions</h2>
            {openPositions.length > 0 && (
              <Button
                variant='destructive'
                onClick={() => setShowCloseAllConfirm(true)}
              >
                Close All
              </Button>
            )}
          </div>

          {openPositions.length === 0
            ? (
              <Card>
                <CardContent className='flex items-center justify-center !p-3'>
                  <p className='text-muted-foreground'>No open positions</p>
                </CardContent>
              </Card>
            )
            : (
              <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
                {openPositions.map((position) => (
                  <PositionCard
                    key={position.id}
                    position={position}
                    onClose={fetchAll}
                  />
                ))}
              </div>
            )}
        </div>
      )}

      {/* Closed/Historical Positions Grid */}
      {displayedClosedPositions.length > 0
        ? (
          <div>
            <div className='flex items-center gap-3 mb-4'>
              <h2 className='text-2xl font-bold'>
                {isToday ? 'Closed Positions' : 'Trades'}
              </h2>
              {(() => {
                const btPositions = displayedClosedPositions.filter(p => p.backtest_run_id)
                const nonBtPositions = displayedClosedPositions.filter(p => !p.backtest_run_id)
                if (btPositions.length === 0) return null
                const btId = btPositions[0].backtest_run_id!
                return (
                  <div className='flex items-center gap-2'>
                    <span
                      className='text-[10px] font-mono px-1.5 py-0.5 rounded bg-purple-500/10 text-purple-400 border border-purple-500/20 cursor-pointer hover:text-purple-300 transition-colors'
                      onClick={() => navigator.clipboard.writeText(btId)}
                      title={`Backtest: ${btId}`}
                    >
                      BT: {btId.substring(0, 8)}
                    </span>
                    {nonBtPositions.length > 0 && (
                      <span className='text-[10px] font-mono px-1.5 py-0.5 rounded bg-blue-500/10 text-blue-400 border border-blue-500/20'>
                        +{nonBtPositions.length} {nonBtPositions.some(p => p.is_live)
                          ? 'LIVE'
                          : 'SIM'}
                      </span>
                    )}
                  </div>
                )
              })()}
            </div>
            <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
              {displayedClosedPositions.map((position) => (
                <PositionCard
                  key={position.id}
                  position={position}
                  isClosed={true}
                />
              ))}
            </div>
          </div>
        )
        : !isToday && (
          <div>
            <h2 className='text-2xl font-bold mb-4'>Trades</h2>
            <Card>
              <CardContent className='flex items-center justify-center !p-3'>
                <p className='text-muted-foreground'>No trades found for this date</p>
              </CardContent>
            </Card>
          </div>
        )}

      <ConfirmDialog
        open={showCloseAllConfirm}
        onOpenChange={setShowCloseAllConfirm}
        title='Close All Positions'
        description={`Are you sure you want to close all ${openPositions.length} open position${
          openPositions.length !== 1 ? 's' : ''
        }? This action cannot be undone.`}
        confirmText={`Close ${openPositions.length} Position${
          openPositions.length !== 1 ? 's' : ''
        }`}
        cancelText='Cancel'
        variant='destructive'
        onConfirm={handleCloseAll}
        loading={closingAll}
      />
    </div>
  )
}
