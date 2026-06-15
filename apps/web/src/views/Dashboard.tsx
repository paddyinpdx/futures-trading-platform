import { api } from '@/api/client'
import type { Position } from '@/api/types'
import { ChartsPanel } from '@/components/trading/ChartsPanel'
import { PositionCard } from '@/components/trading/PositionCard'
import { StatsGrid } from '@/components/trading/StatsGrid'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import type { DirectionalBias, TimeWindow } from '@/types/profile'
import { ALERT_TYPE_MAP, getAlertTypeColor } from '@/utils/alertTypes'
import { computeGateBanner, nowHHMMInPT } from '@/utils/approvalWindow'
import { formatExitReason, getExitReasonColor } from '@/utils/exitReasons'
import { AlertTriangle } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'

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
  max_drawdown: number
  max_drawdown_points?: number | null
  open_count?: number
  carried_over_count?: number
  backtest_run_id?: string | null
}

interface DashboardProps {
  onEditPendingOrder?: (order: Position) => void
}

export function Dashboard({ onEditPendingOrder }: DashboardProps) {
  const {
    openPositions,
    closedPositions,
    carriedOverPositions: storeCarriedOver,
    stuckClosing,
    pendingOrders,
    summary,
    loading,
    fetchAll,
    excludeBacktest,
    backtestRunId,
    setBacktestRunId,
  } = usePositionsStore()
  const { globalDate, isGlobalDateToday, activeProfileTicker } = useSystemStore()
  const [showCloseAllConfirm, setShowCloseAllConfirm] = useState(false)
  const [closingAll, setClosingAll] = useState(false)

  const [ibkrPositions, setIbkrPositions] = useState<
    Array<{ ticker: string; quantity: number; avg_cost: number; unrealized_pnl: number }>
  >([])
  const [ibkrConnected, setIbkrConnected] = useState(false)
  const [ibkrPnlChangedAt, setIbkrPnlChangedAt] = useState<Date | null>(null)
  const [ibkrAgo, setIbkrAgo] = useState('')
  const ibkrPrevPnlRef = useRef<string | null>(null)
  const [positionMismatches, setPositionMismatches] = useState<
    Array<{ ticker: string; ibkr_quantity: number; keryx_quantity: number; difference: number }>
  >([])
  const [stats, setStats] = useState<TradeStats | null>(null)
  const [statsLoading, setStatsLoading] = useState(false)

  const [historicalPositions, setHistoricalPositions] = useState<Position[]>([])

  const [carriedOverPositions, setCarriedOverPositions] = useState<Position[]>([])

  const [historicalOpenPositions, setHistoricalOpenPositions] = useState<Position[]>([])

  // Track the current request to prevent race conditions when switching dates quickly
  const abortControllerRef = useRef<AbortController | null>(null)

  const isToday = isGlobalDateToday()

  // Banner flips on PT minute boundaries; profile is refetched on date change.
  const [approvalWindow, setApprovalWindow] = useState<TimeWindow | null>(null)
  const [directionalBias, setDirectionalBias] = useState<DirectionalBias | null>(null)
  const [nowPtMinute, setNowPtMinute] = useState(() => nowHHMMInPT())
  useEffect(() => {
    if (!isToday) return
    let cancelled = false
    api.getActiveProfile()
      .then((p) => {
        if (cancelled) return
        setApprovalWindow(p.settings?.management?.approval_window ?? null)
        setDirectionalBias(p.settings?.management?.directional_bias ?? null)
      })
      .catch(() => {
        if (cancelled) return
        setApprovalWindow(null)
        setDirectionalBias(null)
      })
    return () => {
      cancelled = true
    }
  }, [isToday])
  useEffect(() => {
    if (!approvalWindow?.enabled) return
    const tick = () => setNowPtMinute(nowHHMMInPT())
    const interval = setInterval(tick, 30_000)
    return () => clearInterval(interval)
  }, [approvalWindow?.enabled])
  const gate = isToday
    ? computeGateBanner(approvalWindow, directionalBias, nowPtMinute)
    : null

  // Fetch stats and positions for any date (unified approach)
  const fetchData = useCallback(async () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
    }

    const abortController = new AbortController()
    abortControllerRef.current = abortController

    setStatsLoading(true)
    // Pass backtestRunId when in backtest mode (not excluding) to pin to a specific run
    const runIdParam = !excludeBacktest ? backtestRunId || undefined : undefined
    try {
      if (isToday) {
        // Today (both Actual and Backtest): store owns positions via fetchAll(),
        // which reads excludeBacktest from the store and passes it to API calls.
        // We also fetch stats separately for the local stats state.
        fetchAll()
        const excludeParam = excludeBacktest || undefined
        const statsData = await api.getTradeStats(globalDate, excludeParam, runIdParam)
        if (abortController.signal.aborted) return
        setStats(statsData)
        if (statsData.backtest_run_id) setBacktestRunId(statsData.backtest_run_id)
        setHistoricalPositions([])
        setCarriedOverPositions([])
        setHistoricalOpenPositions([])
      } else {
        // Historical: fetch positions and stats directly from API
        const excludeParam = excludeBacktest || undefined
        const [positionData, statsData] = await Promise.all([
          api.getClosedPositions(globalDate, excludeParam, runIdParam),
          api.getTradeStats(globalDate, excludeParam, runIdParam),
        ])

        if (abortController.signal.aborted) return

        setHistoricalPositions(positionData.trades)
        setCarriedOverPositions(positionData.carried_over)
        setHistoricalOpenPositions(positionData.open_positions)
        setStats(statsData)
        if (statsData.backtest_run_id) setBacktestRunId(statsData.backtest_run_id)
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
  }, [globalDate, isToday, excludeBacktest, backtestRunId, fetchAll])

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
        const runIdParam = !excludeBacktest ? backtestRunId || undefined : undefined
        const statsData = await api.getTradeStats(globalDate, excludeParam, runIdParam)
        setStats(statsData)
      } catch (error) {
        console.error('Failed to refresh stats:', error)
      }
    }
    refetchStats()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- stats is intentionally excluded to prevent infinite loop
  }, [isToday, excludeBacktest, backtestRunId, openCount, closedCount, globalDate])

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
      await api.closeAllTrades(excludeBacktest || undefined)
      fetchAll()
    } catch (error) {
      console.error('Failed to close all trades:', error)
    } finally {
      setClosingAll(false)
    }
  }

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

  return (
    <div className='space-y-6'>
      <StatsGrid
        totalTrades={stats?.total_trades ?? 0}
        wins={stats?.wins ?? 0}
        losses={stats?.losses ?? 0}
        totalPoints={resolvedPoints}
        totalPnl={resolvedPnl}
        winRate={stats?.win_rate ?? 0}
        maxDrawdown={stats?.max_drawdown}
        maxDrawdownPoints={stats?.max_drawdown_points}
        openCount={stats?.open_count ?? 0}
        carriedOverCount={stats?.carried_over_count ?? 0}
        backtestOpenWarning={!excludeBacktest && (stats?.open_count ?? 0) > 0}
      />

      {(stats?.source_breakdown && Object.keys(stats.source_breakdown).length > 0) && (
        <Card>
          <CardContent className='py-3'>
            <div className='flex flex-wrap items-center gap-x-6 gap-y-2 text-sm'>
              {Object.entries(stats.source_breakdown)
                .sort(([, a], [, b]) => b - a)
                .map(([source, count]) => (
                  <span key={source} className={getAlertTypeColor(source)}>
                    {ALERT_TYPE_MAP[source.toUpperCase()]?.icon ?? '📢'} {source}: {count}
                  </span>
                ))}
              {stats?.exit_breakdown && Object.keys(stats.exit_breakdown).length > 0 && (
                <>
                  <span className='text-muted-foreground'>|</span>
                  {Object.entries(stats.exit_breakdown)
                    .sort(([, a], [, b]) => b - a)
                    .map(([reason, count]) => (
                      <span key={reason} className={getExitReasonColor(reason)}>
                        {formatExitReason(reason)}: {count}
                      </span>
                    ))}
                </>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      {gate?.show && (
        <div
          className={`text-center font-bold mb-2 leading-none ${
            gate.severity === 'block' ? 'text-red-700' : 'text-red-500'
          }`}
          style={{ fontSize: '2.625rem' }}
          role='alert'
          aria-label={gate.headline}
          title={gate.detail}
        >
          {gate.headline}
          {gate.untilEnd ? ` until ${gate.untilEnd}` : ''}
        </div>
      )}
      {(() => {
        const d = new Date(globalDate + 'T15:00:00')
        const dayOfWeek = d.getDay() // 0=Sun, 6=Sat
        let sessionStart: Date
        let sessionEnd: Date
        if (dayOfWeek === 0) {
          // Sunday: Globex opens Sun 3PM PT → Mon 3PM PT
          sessionStart = new Date(d)
          sessionEnd = new Date(d)
          sessionEnd.setDate(sessionEnd.getDate() + 1)
        } else {
          sessionStart = new Date(d)
          sessionStart.setDate(sessionStart.getDate() - 1)
          sessionEnd = new Date(d)
        }
        const fmt = (dt: Date) =>
          dt.toLocaleDateString('en-US', {
            month: 'short',
            day: 'numeric',
            timeZone: 'America/Los_Angeles',
          })
        return (
          <div className='text-center text-sm text-muted-foreground mb-1'>
            Trading Session: 1500 PT {fmt(sessionStart)} — 1500 PT {fmt(sessionEnd)}
          </div>
        )
      })()}
      <ChartsPanel
        ticker={activeProfileTicker ?? 'MES'}
        date={globalDate}
        closedTrades={displayedClosedPositions}
        openTrades={isToday ? openPositions : historicalOpenPositions}
        carriedOverTrades={displayedCarriedOver}
        backtestRunId={backtestRunId ?? undefined}
      />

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
                  <PositionCard
                    key={order.id}
                    position={order}
                    isPending
                    onCancelPending={fetchAll}
                    onEditPending={onEditPendingOrder}
                  />
                ))}
              </div>
            )}
        </div>
      )}

      {(() => {
        const displayedOpenPositions = isToday ? openPositions : historicalOpenPositions
        const stuckClosingToShow = isToday ? stuckClosing : []
        const totalOpenToShow = displayedOpenPositions.length + stuckClosingToShow.length
        if (!isToday && displayedOpenPositions.length === 0) return null
        return (
          <div>
            <div className='flex items-center justify-between mb-4'>
              <h2 className='text-2xl font-bold flex items-center gap-2'>
                Open Positions
                {stuckClosingToShow.length > 0 && (
                  <span
                    className='text-amber-400'
                    title={`${stuckClosingToShow.length} trade(s) stuck in CLOSING status >60s — IBKR-side may still hold exposure`}
                  >
                    <AlertTriangle className='h-5 w-5' />
                  </span>
                )}
              </h2>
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
                  <span
                    className='relative group cursor-help text-amber-400'
                    title={positionMismatches.map(m => {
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
                      return `IBKR ${m.ticker} ${ibkrDir} ${
                        Math.abs(m.ibkr_quantity)
                      } vs Keryx ${keryxDir} ${Math.abs(m.keryx_quantity)} (diff: ${
                        m.difference > 0 ? '+' : ''
                      }${m.difference})`
                    }).join(' | ')}
                  >
                    <svg
                      xmlns='http://www.w3.org/2000/svg'
                      viewBox='0 0 24 24'
                      fill='currentColor'
                      className='w-5 h-5 inline-block'
                    >
                      <path
                        fillRule='evenodd'
                        d='M9.401 3.003c1.155-2 4.043-2 5.197 0l7.355 12.748c1.154 2-.29 4.499-2.599 4.499H4.645c-2.309 0-3.752-2.5-2.598-4.5L9.4 3.004zM12 8.25a.75.75 0 01.75.75v3.75a.75.75 0 01-1.5 0V9a.75.75 0 01.75-.75zm0 8.25a.75.75 0 100-1.5.75.75 0 000 1.5z'
                        clipRule='evenodd'
                      />
                    </svg>
                    <span className='invisible group-hover:visible absolute left-1/2 -translate-x-1/2 top-full mt-1 z-50 whitespace-nowrap rounded bg-gray-900 border border-amber-500/50 px-3 py-1.5 text-[0.8rem] text-amber-300 font-semibold shadow-lg'>
                      {positionMismatches.map((m, i) => {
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

            {totalOpenToShow === 0
              ? (
                <Card>
                  <CardContent className='flex items-center justify-center !p-3'>
                    <p className='text-muted-foreground'>No open positions</p>
                  </CardContent>
                </Card>
              )
              : (
                <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
                  {stuckClosingToShow.map((position) => (
                    <PositionCard
                      key={position.id}
                      position={position}
                      onClose={fetchAll}
                    />
                  ))}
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

      {displayedClosedPositions.length > 0
        ? (
          <div>
            <h2 className='text-2xl font-bold mb-4'>Closed Positions</h2>
            <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
              {displayedClosedPositions.map((position) => (
                <PositionCard
                  key={position.id}
                  position={position}
                  isClosed={true}
                  isCarriedOver={position.is_carried_over ?? false}
                  tradingDate={globalDate}
                />
              ))}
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

      {displayedCarriedOver.length > 0 && (
        <div>
          <div className='flex items-center gap-3 mb-4'>
            <h2 className='text-2xl font-bold'>Carried Over</h2>
            <span className='text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400 border border-amber-500/20'>
              Closed on later session
            </span>
          </div>
          <div className='grid gap-4 md:grid-cols-2 lg:grid-cols-3'>
            {displayedCarriedOver.map((position) => (
              <PositionCard
                key={position.id}
                position={position}
                isClosed={true}
                isCarriedOver={true}
                tradingDate={globalDate}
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
