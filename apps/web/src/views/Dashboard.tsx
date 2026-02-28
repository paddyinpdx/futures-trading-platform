import { api } from '@/api/client'
import type { Position } from '@/api/types'
import { EquityCurveChart } from '@/components/trading/EquityCurveChart'
import { PendingOrderCard } from '@/components/trading/PendingOrderCard'
import { PositionCard } from '@/components/trading/PositionCard'
import { StatsGrid } from '@/components/trading/StatsGrid'
import { TradeBreakdownCard } from '@/components/trading/TradeBreakdownCard'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { type PendingOrder, usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { useCallback, useEffect, useRef, useState } from 'react'

// Shared stats interface - same data for today and historical
interface TradeStats {
  total_trades: number
  wins: number
  losses: number
  win_rate: number
  total_pnl_dollars: number
  total_points: number
  unrealized_pnl_dollars?: number
  unrealized_points?: number
  exit_breakdown: Record<string, number>
  source_breakdown: Record<string, number>
  equity_curve: [number, number][]
  max_profit: number
  max_profit_points?: number | null
  max_drawdown: number
  max_drawdown_points?: number | null
  open_count?: number
  carried_over_count?: number
  backtest_run_id?: string | null
}

const EMPTY_EQUITY_CURVE: [number, number][] = []

interface DashboardProps {
  onEditPendingOrder?: (order: PendingOrder) => void
}

export function Dashboard({ onEditPendingOrder }: DashboardProps) {
  const {
    openPositions,
    closedPositions,
    carriedOverPositions: storeCarriedOver,
    pendingOrders,
    summary,
    loading,
    fetchAll,
    excludeBacktest,
    setExcludeBacktest,
  } = usePositionsStore()
  const { globalDate, isGlobalDateToday } = useSystemStore()
  const [showCloseAllConfirm, setShowCloseAllConfirm] = useState(false)
  const [closingAll, setClosingAll] = useState(false)

  // IBKR Positions state
  const [ibkrPositions, setIbkrPositions] = useState<
    Array<{ ticker: string; quantity: number; avg_cost: number; unrealized_pnl: number }>
  >([])
  const [ibkrConnected, setIbkrConnected] = useState(false)
  const [ibkrPnlChangedAt, setIbkrPnlChangedAt] = useState<Date | null>(null)
  const [ibkrAgo, setIbkrAgo] = useState('')
  const ibkrPrevPnlRef = useRef<string | null>(null)
  // Position reconciliation state
  const [positionMismatches, setPositionMismatches] = useState<
    Array<{ ticker: string; ibkr_quantity: number; keryx_quantity: number; difference: number }>
  >([])
  // Unified stats - used for both today and historical (same format)
  const [stats, setStats] = useState<TradeStats | null>(null)
  const [statsLoading, setStatsLoading] = useState(false)

  // Historical positions (for the positions grid when viewing past dates)
  const [historicalPositions, setHistoricalPositions] = useState<Position[]>([])

  // Carried-over trades (opened on viewed date but closed on a later date)
  const [carriedOverPositions, setCarriedOverPositions] = useState<Position[]>([])

  // Historical open positions (still open during the viewed date)
  const [historicalOpenPositions, setHistoricalOpenPositions] = useState<Position[]>([])

  // Track the current request to prevent race conditions when switching dates quickly
  const abortControllerRef = useRef<AbortController | null>(null)

  // Persist backtest run ID across toggle — excludeBacktest stats won't include it
  const backtestRunIdRef = useRef<string | null>(null)

  const isToday = isGlobalDateToday()

  // Reset excludeBacktest and cached backtest run ID when date changes.
  // If navigated from Backtester (backtestProfileName is set), default to Backtest view.
  useEffect(() => {
    const fromBacktest = useSystemStore.getState().backtestProfileName !== null
    setExcludeBacktest(!fromBacktest)
    backtestRunIdRef.current = null
  }, [globalDate, setExcludeBacktest])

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
        // Today (both Actual and Backtest): store owns positions via fetchAll(),
        // which reads excludeBacktest from the store and passes it to API calls.
        // We also fetch stats separately for the local stats state.
        fetchAll()
        const excludeParam = excludeBacktest || undefined
        const statsData = await api.getTradeStats(undefined, excludeParam)
        if (abortController.signal.aborted) return
        setStats(statsData)
        backtestRunIdRef.current = statsData.backtest_run_id ?? null
        setHistoricalPositions([])
        setCarriedOverPositions([])
        setHistoricalOpenPositions([])
      } else {
        // Historical: fetch positions and stats directly from API
        const excludeParam = excludeBacktest || undefined
        const [positionData, statsData] = await Promise.all([
          api.getClosedPositions(globalDate, excludeParam),
          api.getTradeStats(globalDate, excludeParam),
        ])

        if (abortController.signal.aborted) return

        setHistoricalPositions(positionData.trades)
        setCarriedOverPositions(positionData.carried_over)
        setHistoricalOpenPositions(positionData.open_positions)
        setStats(statsData)
        backtestRunIdRef.current = statsData.backtest_run_id ?? null
      }
    } catch (error) {
      if (abortController.signal.aborted) return
      console.error('Failed to fetch data:', error)
      setHistoricalPositions([])
      setCarriedOverPositions([])
      setHistoricalOpenPositions([])
      setStats(null)
    } finally {
      if (!abortController.signal.aborted) {
        setStatsLoading(false)
      }
    }
  }, [globalDate, isToday, excludeBacktest, fetchAll])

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
        const excludeParam = excludeBacktest || undefined
        const statsData = await api.getTradeStats(undefined, excludeParam)
        setStats(statsData)
      } catch (error) {
        console.error('Failed to refresh stats:', error)
      }
    }
    refetchStats()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- stats is intentionally excluded to prevent infinite loop
  }, [isToday, excludeBacktest, openCount, closedCount])

  // IBKR Positions + Reconciliation polling — every 15s when viewing today
  useEffect(() => {
    if (!isToday) {
      setIbkrPositions([])
      setIbkrConnected(false)
      setIbkrPnlChangedAt(null)
      setIbkrAgo('')
      setPositionMismatches([])
      ibkrPrevPnlRef.current = null
      return
    }

    let cancelled = false
    const fetchPositions = async () => {
      try {
        const [posData, reconData] = await Promise.all([
          api.getBrokerPositions(),
          api.getPositionReconciliation(),
        ])
        if (cancelled) return
        setIbkrPositions(posData.positions)
        setIbkrConnected(posData.connected)

        // Track when P&L actually changed (not just when we polled)
        const pnlKey = posData.positions.map(p => `${p.ticker}:${p.unrealized_pnl}`).join('|')
        if (pnlKey !== ibkrPrevPnlRef.current) {
          ibkrPrevPnlRef.current = pnlKey
          setIbkrPnlChangedAt(new Date())
        }

        setPositionMismatches(reconData.mismatches)
      } catch {
        // Silent — don't disrupt dashboard for IBKR polling failures
      }
    }

    fetchPositions()
    const interval = setInterval(fetchPositions, 15000)
    return () => {
      cancelled = true
      clearInterval(interval)
    }
  }, [isToday])

  // IBKR "ago" timer — shows time since P&L last changed
  useEffect(() => {
    if (!ibkrPnlChangedAt) return
    const update = () => {
      const secs = Math.floor((Date.now() - ibkrPnlChangedAt.getTime()) / 1000)
      setIbkrAgo(secs < 60 ? `${secs}s ago` : `${Math.floor(secs / 60)}m ago`)
    }
    update()
    const interval = setInterval(update, 1000)
    return () => clearInterval(interval)
  }, [ibkrPnlChangedAt])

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

  // Positions to display — today always uses store (WebSocket-updated), historical uses local state
  const useStorePositions = isToday
  const displayedClosedPositions = useStorePositions ? closedPositions : historicalPositions
  const displayedCarriedOver = useStorePositions ? storeCarriedOver : carriedOverPositions

  // Resolve points/P&L: use real-time WebSocket summary for today in Actual mode only.
  // WebSocket summary only tracks live/non-backtest data, so backtest mode must use stats.
  const useRealtimeSummary = isToday && excludeBacktest
  const resolvedPoints = useRealtimeSummary && summary?.total_points !== undefined
    ? summary.total_points
    : (stats?.total_points ?? 0)
  const resolvedPnl = useRealtimeSummary && summary
    ? summary.total_pnl_dollars
    : (stats?.total_pnl_dollars ?? 0)

  const btRunId = backtestRunIdRef.current

  return (
    <div className='space-y-6'>
      {/* Data source selector */}
      {btRunId && (
        <div className='flex items-center gap-5 pl-4'>
          <label className='flex items-center gap-2 cursor-pointer'>
            <input
              type='radio'
              name='data-source'
              checked={excludeBacktest}
              onChange={() => setExcludeBacktest(true)}
              className='accent-emerald-500'
            />
            <span
              className={`text-base ${
                excludeBacktest ? 'text-foreground font-semibold' : 'text-muted-foreground'
              }`}
            >
              Actual
            </span>
          </label>
          <label className='flex items-center gap-2 cursor-pointer'>
            <input
              type='radio'
              name='data-source'
              checked={!excludeBacktest}
              onChange={() => setExcludeBacktest(false)}
              className='accent-purple-500'
            />
            <span
              className={`text-base ${
                !excludeBacktest ? 'text-foreground font-semibold' : 'text-muted-foreground'
              }`}
            >
              Backtest
            </span>
            <span
              className={`text-[10px] font-mono px-1.5 py-0.5 rounded border cursor-pointer transition-colors ${
                excludeBacktest
                  ? 'bg-purple-500/5 text-purple-400/40 border-purple-500/10'
                  : 'bg-purple-500/10 text-purple-400 border-purple-500/20 hover:text-purple-300'
              }`}
              onClick={(e) => {
                e.preventDefault()
                navigator.clipboard.writeText(btRunId)
              }}
              title={`Click to copy: ${btRunId}`}
            >
              {btRunId.substring(0, 8)}
            </span>
          </label>
        </div>
      )}

      {/* Stats Row */}
      <StatsGrid
        totalTrades={stats?.total_trades ?? 0}
        wins={stats?.wins ?? 0}
        losses={stats?.losses ?? 0}
        totalPoints={resolvedPoints}
        totalPnl={resolvedPnl}
        winRate={stats?.win_rate ?? 0}
        maxProfit={stats?.max_profit}
        maxProfitPoints={stats?.max_profit_points}
        maxDrawdown={stats?.max_drawdown}
        maxDrawdownPoints={stats?.max_drawdown_points}
        openCount={stats?.open_count ?? 0}
        carriedOverCount={stats?.carried_over_count ?? 0}
      />

      {/* Trade Alert Types + Exit Breakdown */}
      <TradeBreakdownCard
        alertTypeCounts={stats?.source_breakdown}
        exitBreakdown={stats?.exit_breakdown}
      />

      {/* Equity Curve Chart - memoised to avoid re-rendering on P&L updates */}
      <EquityCurveChart equityCurve={stats?.equity_curve ?? EMPTY_EQUITY_CURVE} />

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

      {/* Open Positions Grid */}
      {(() => {
        const displayedOpenPositions = isToday ? openPositions : historicalOpenPositions
        if (!isToday && displayedOpenPositions.length === 0) return null
        return (
          <div>
            <div className='flex items-center justify-between mb-4'>
              <h2 className='text-2xl font-bold'>Open Positions</h2>
              <div className='flex items-center gap-4'>
                {isToday && (
                  <span className='text-[0.9rem] text-muted-foreground'>
                    <img src='/ibkr-logo.png' alt='IBKR' className='inline h-5 w-5 mr-1 -mt-0.5' />
                    <span className='text-white font-bold'>IBKR POSITIONS</span>: {!ibkrConnected
                      ? <span className='text-destructive'>Disconnected</span>
                      : ibkrPositions.length === 0
                      ? (
                        <>
                          <span>FLAT</span>
                          {ibkrAgo && (
                            <span className='inline-block w-16 text-center text-[1em]'>
                              {ibkrAgo}
                            </span>
                          )}
                        </>
                      )
                      : ibkrPositions.map((p, i) => (
                        <span key={p.ticker}>
                          {i > 0 && ' | '}
                          {p.ticker}{' '}
                          <span className={p.quantity > 0 ? 'text-green-500' : 'text-destructive'}>
                            {p.quantity > 0 ? 'LONG' : 'SHORT'}
                          </span>{' '}
                          <span className='font-bold'>{Math.abs(p.quantity)}</span>
                          {' · '}
                          Avg ${p.avg_cost.toLocaleString(undefined, {
                            minimumFractionDigits: 2,
                            maximumFractionDigits: 2,
                          })}
                          {' · '}
                          <span
                            className={`font-bold ${
                              p.unrealized_pnl >= 0
                                ? 'text-green-500'
                                : 'text-destructive'
                            }`}
                          >
                            {p.unrealized_pnl >= 0 ? '+$' : '-$'}
                            {Math.abs(p.unrealized_pnl).toLocaleString(undefined, {
                              minimumFractionDigits: 2,
                              maximumFractionDigits: 2,
                            })}
                          </span>
                          {i === ibkrPositions.length - 1 && ibkrAgo && (
                            <span className='inline-block w-16 text-center text-[1em]'>
                              {ibkrAgo}
                            </span>
                          )}
                        </span>
                      ))}
                  </span>
                )}
                {isToday && positionMismatches.length > 0 && (
                  <span className='text-[0.85rem] text-amber-400 font-semibold'>
                    MISMATCH: {positionMismatches.map((m, i) => {
                      const ibkrDir = m.ibkr_quantity > 0
                        ? 'LONG'
                        : m.ibkr_quantity < 0
                        ? 'SHORT'
                        : 'FLAT'
                      const keryxDir = m.keryx_quantity > 0
                        ? 'LONG'
                        : m.keryx_quantity < 0
                        ? 'SHORT'
                        : 'FLAT'
                      return (
                        <span key={m.ticker}>
                          {i > 0 && ' | '}
                          IBKR {m.ticker} {ibkrDir} {Math.abs(m.ibkr_quantity)}
                          {' vs '}
                          Keryx {keryxDir} {Math.abs(m.keryx_quantity)}
                          {' (diff: '}
                          {m.difference > 0 ? '+' : ''}
                          {m.difference}
                          {')'}
                        </span>
                      )
                    })}
                  </span>
                )}
                {isToday && openPositions.length > 0 && (
                  <Button
                    variant='destructive'
                    onClick={() => setShowCloseAllConfirm(true)}
                  >
                    Close All
                  </Button>
                )}
              </div>
            </div>

            {displayedOpenPositions.length === 0
              ? (
                <Card>
                  <CardContent className='flex items-center justify-center !p-3'>
                    <p className='text-muted-foreground'>No open positions</p>
                  </CardContent>
                </Card>
              )
              : (
                <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
                  {displayedOpenPositions.map((position) => (
                    <PositionCard
                      key={position.id}
                      position={position}
                      onClose={isToday ? fetchAll : undefined}
                      isCarriedOver={!isToday}
                    />
                  ))}
                </div>
              )}
          </div>
        )
      })()}

      {/* Closed/Historical Positions Grid */}
      {displayedClosedPositions.length > 0
        ? (
          <div>
            <h2 className='text-2xl font-bold mb-4'>Closed Positions</h2>
            <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
              {displayedClosedPositions.map((position) => {
                const openedDate = new Date(position.opened_at).toLocaleDateString('en-CA')
                return (
                  <PositionCard
                    key={position.id}
                    position={position}
                    isClosed={true}
                    isCarriedOver={openedDate !== globalDate}
                  />
                )
              })}
            </div>
          </div>
        )
        : !isToday && displayedCarriedOver.length === 0 && (
          <div>
            <h2 className='text-2xl font-bold mb-4'>Closed Positions</h2>
            <Card>
              <CardContent className='flex items-center justify-center !p-3'>
                <p className='text-muted-foreground'>No closed positions for this date</p>
              </CardContent>
            </Card>
          </div>
        )}

      {/* Carried Over Trades - opened on this date but closed on a later date */}
      {displayedCarriedOver.length > 0 && (
        <div>
          <div className='flex items-center gap-3 mb-4'>
            <h2 className='text-2xl font-bold'>Carried Over</h2>
            <span className='text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400 border border-amber-500/20'>
              Closed on later date
            </span>
          </div>
          <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
            {displayedCarriedOver.map((position) => (
              <PositionCard
                key={position.id}
                position={position}
                isClosed={true}
                isCarriedOver={true}
              />
            ))}
          </div>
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
