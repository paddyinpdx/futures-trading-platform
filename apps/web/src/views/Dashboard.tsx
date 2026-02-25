import { api } from '@/api/client'
import type { Position } from '@/api/types'
import { EquityCurveChart } from '@/components/trading/EquityCurveChart'
import { IBKRExecutionsDialog } from '@/components/trading/IBKRExecutionsDialog'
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
  } = usePositionsStore()
  const { globalDate, isGlobalDateToday } = useSystemStore()
  const [showCloseAllConfirm, setShowCloseAllConfirm] = useState(false)
  const [closingAll, setClosingAll] = useState(false)
  const [excludeBacktest, setExcludeBacktest] = useState(true)
  const [showIBKRExecutions, setShowIBKRExecutions] = useState(false)

  // Unified stats - used for both today and historical (same format)
  const [stats, setStats] = useState<TradeStats | null>(null)
  const [statsLoading, setStatsLoading] = useState(false)

  // IBKR broker P&L (only in non-backtest mode)
  const [ibkrPnl, setIbkrPnl] = useState<number | null>(null)
  const [ibkrPoints, setIbkrPoints] = useState<number | null>(null)
  const [unlinkedFillCount, setUnlinkedFillCount] = useState(0)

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

  // Reset excludeBacktest and cached backtest run ID when date changes
  useEffect(() => {
    setExcludeBacktest(true)
    backtestRunIdRef.current = null
  }, [globalDate])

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
      if (excludeBacktest) {
        // Live-Only mode: bypass Effective State, fetch directly from API
        const dateParam = isToday ? undefined : globalDate
        const [positionData, statsData, brokerPnl] = await Promise.all([
          api.getClosedPositions(dateParam, true),
          api.getTradeStats(dateParam, true),
          api.getBrokerDailyPnl(globalDate, 'MES'),
        ])
        if (abortController.signal.aborted) return
        setHistoricalPositions(positionData.trades)
        setCarriedOverPositions(positionData.carried_over)
        setHistoricalOpenPositions(positionData.open_positions)
        setStats(statsData)
        backtestRunIdRef.current = statsData.backtest_run_id ?? null
        setIbkrPnl(brokerPnl.net_pnl)
        setIbkrPoints(brokerPnl.points)
        setUnlinkedFillCount(brokerPnl.unlinked_fill_count)
      } else if (isToday) {
        // For today: fetch positions from store + stats from API
        fetchAll()
        const statsData = await api.getTradeStats()
        if (abortController.signal.aborted) return
        setStats(statsData)
        backtestRunIdRef.current = statsData.backtest_run_id ?? null
        setHistoricalPositions([])
        setHistoricalOpenPositions([])
        setIbkrPnl(null)
        setIbkrPoints(null)
        setUnlinkedFillCount(0)
      } else {
        // For historical: fetch both positions and stats from API
        const [positionData, statsData] = await Promise.all([
          api.getClosedPositions(globalDate),
          api.getTradeStats(globalDate),
        ])

        if (abortController.signal.aborted) return

        setHistoricalPositions(positionData.trades)
        setCarriedOverPositions(positionData.carried_over)
        setHistoricalOpenPositions(positionData.open_positions)
        setStats(statsData)
        backtestRunIdRef.current = statsData.backtest_run_id ?? null
        setIbkrPnl(null)
        setIbkrPoints(null)
        setUnlinkedFillCount(0)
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

  // Re-fetch stats when positions change (for today only, not in excludeBacktest mode)
  // This ensures stats update when trades open/close via WebSocket
  const openCount = openPositions.length
  const closedCount = closedPositions.length
  useEffect(() => {
    if (!isToday || excludeBacktest) return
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
  }, [isToday, excludeBacktest, openCount, closedCount])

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
  const isLoading = (isToday && !excludeBacktest)
    ? (loading && openPositions.length === 0 && closedPositions.length === 0) || statsLoading
    : statsLoading

  if (isLoading) {
    return (
      <div className='flex items-center justify-center h-64'>
        <p className='text-muted-foreground'>Loading positions...</p>
      </div>
    )
  }

  // Positions to display — excludeBacktest always uses API-fetched positions
  const useStorePositions = isToday && !excludeBacktest
  const displayedClosedPositions = useStorePositions ? closedPositions : historicalPositions
  const displayedCarriedOver = useStorePositions ? storeCarriedOver : carriedOverPositions

  // Resolve points/P&L: use real-time WebSocket summary for today (non-excludeBacktest), stats for historical
  const resolvedPoints = useStorePositions && summary?.total_points !== undefined
    ? summary.total_points
    : (stats?.total_points ?? 0)
  const resolvedPnl = useStorePositions && summary
    ? summary.total_pnl_dollars
    : (stats?.total_pnl_dollars ?? 0)

  const btRunId = backtestRunIdRef.current

  return (
    <div className='space-y-6'>
      {/* Data source selector + IBKR Fills button */}
      <div className='flex items-center gap-3'>
        {btRunId && (
          <div className='flex items-center gap-4'>
            <label className='flex items-center gap-1.5 cursor-pointer'>
              <input
                type='radio'
                name='data-source'
                checked={excludeBacktest}
                onChange={() => setExcludeBacktest(true)}
                className='accent-emerald-500'
              />
              <span
                className={`text-sm ${
                  excludeBacktest ? 'text-foreground font-medium' : 'text-muted-foreground'
                }`}
              >
                IBKR
              </span>
            </label>
            <label className='flex items-center gap-1.5 cursor-pointer'>
              <input
                type='radio'
                name='data-source'
                checked={!excludeBacktest}
                onChange={() => setExcludeBacktest(false)}
                className='accent-purple-500'
              />
              <span
                className={`text-sm ${
                  !excludeBacktest ? 'text-foreground font-medium' : 'text-muted-foreground'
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
        <Button
          variant='outline'
          size='sm'
          onClick={() => setShowIBKRExecutions(true)}
          disabled={!excludeBacktest}
          title={!excludeBacktest ? 'IBKR fills not available for backtest trades' : undefined}
          className={btRunId ? 'ml-auto' : 'ml-auto'}
        >
          IBKR Fills
        </Button>
      </div>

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
        ibkrPnl={ibkrPnl}
        ibkrPoints={ibkrPoints}
        unlinkedFillCount={unlinkedFillCount}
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
              {isToday && openPositions.length > 0 && (
                <Button
                  variant='destructive'
                  onClick={() => setShowCloseAllConfirm(true)}
                >
                  Close All
                </Button>
              )}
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

      <IBKRExecutionsDialog
        isOpen={showIBKRExecutions}
        onClose={() => setShowIBKRExecutions(false)}
        date={globalDate}
        ticker='MES'
      />
    </div>
  )
}
