import { useEffect, useState, useCallback, useRef } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { PositionCard } from '@/components/trading/PositionCard'
import { PendingOrderCard } from '@/components/trading/PendingOrderCard'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { api } from '@/api/client'
import type { Position } from '@/api/types'

interface DashboardProps {
  onEditPendingOrder?: (order: any) => void
}

export function Dashboard({ onEditPendingOrder }: DashboardProps) {
  const { openPositions, closedPositions, pendingOrders, summary, loading, fetchAll } = usePositionsStore()
  const { globalDate, isGlobalDateToday } = useSystemStore()
  const [showCloseAllConfirm, setShowCloseAllConfirm] = useState(false)
  const [closingAll, setClosingAll] = useState(false)

  // Historical data state (used when viewing past dates)
  const [historicalPositions, setHistoricalPositions] = useState<Position[]>([])
  const [historicalLoading, setHistoricalLoading] = useState(false)

  // Track the current request to prevent race conditions when switching dates quickly
  const abortControllerRef = useRef<AbortController | null>(null)

  const isToday = isGlobalDateToday()

  // Fetch historical positions when date changes
  const fetchHistorical = useCallback(async () => {
    if (isToday) return

    // Cancel any in-flight request
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
    }

    // Create new abort controller for this request
    const abortController = new AbortController()
    abortControllerRef.current = abortController

    setHistoricalLoading(true)
    try {
      const positions = await api.getHistoricalPositions(globalDate)

      // Check if this request was aborted (newer request started)
      if (abortController.signal.aborted) return

      // Sort by opened_at ascending for chronological display
      positions.sort((a, b) => new Date(a.opened_at).getTime() - new Date(b.opened_at).getTime())
      setHistoricalPositions(positions)
    } catch (error) {
      // Ignore abort errors
      if (abortController.signal.aborted) return
      console.error('Failed to fetch historical positions:', error)
      setHistoricalPositions([])
    } finally {
      // Only clear loading if this is still the current request
      if (!abortController.signal.aborted) {
        setHistoricalLoading(false)
      }
    }
  }, [globalDate, isToday])

  useEffect(() => {
    if (isToday) {
      // Fetch live data (Header handles global polling)
      fetchAll()
    } else {
      // Fetch historical data for the selected date
      fetchHistorical()
    }

    // Cleanup: abort any pending request on unmount or when dependencies change
    return () => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort()
      }
    }
  }, [isToday, fetchAll, fetchHistorical])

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
    ? (loading && openPositions.length === 0 && closedPositions.length === 0)
    : historicalLoading

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64">
        <p className="text-muted-foreground">Loading positions...</p>
      </div>
    )
  }

  // Calculate points for a position (direction-aware)
  const calculatePoints = (p: ClosedPosition) => {
    if (!p.exit_price || !p.entry_price) return 0
    const diff = p.exit_price - p.entry_price
    return p.direction === 'short' ? -diff : diff
  }

  // Calculate summary stats for historical view
  const historicalSummary = !isToday ? {
    total_trades: historicalPositions.length,
    total_pnl_dollars: historicalPositions.reduce((sum, p) => sum + (p.pnl_dollars || 0), 0),
    total_points: historicalPositions.reduce((sum, p) => sum + calculatePoints(p), 0),
    wins: historicalPositions.filter(p => (p.pnl_dollars || 0) > 0).length,
    losses: historicalPositions.filter(p => (p.pnl_dollars || 0) < 0).length,
  } : null

  // Calculate total points for today's closed positions
  const todayTotalPoints = closedPositions.reduce((sum, p) => sum + calculatePoints(p), 0)

  // Positions to display
  const displayedClosedPositions = isToday ? closedPositions : historicalPositions

  return (
    <div className="space-y-6">
      {/* Stats Row */}
      <div className="grid gap-4 md:grid-cols-5">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">
              {isToday ? 'Open Positions' : 'Total Trades'}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              {isToday ? (summary?.open_count ?? 0) : historicalSummary?.total_trades}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">
              {isToday ? 'Closed Today' : 'Win / Loss'}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              {isToday
                ? (summary?.closed_count ?? 0)
                : `${historicalSummary?.wins}W / ${historicalSummary?.losses}L`
              }
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Total Points</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              {isToday
                ? <span className={todayTotalPoints >= 0 ? 'text-green-500' : 'text-red-500'}>
                    {todayTotalPoints >= 0 ? '+' : ''}{todayTotalPoints.toFixed(1)}
                  </span>
                : historicalSummary && <span className={historicalSummary.total_points >= 0 ? 'text-green-500' : 'text-red-500'}>
                    {historicalSummary.total_points >= 0 ? '+' : ''}{historicalSummary.total_points.toFixed(1)}
                  </span>
              }
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Total P&L</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              {isToday
                ? summary && <PnLDisplay value={summary.total_pnl_dollars} type="currency" />
                : historicalSummary && <PnLDisplay value={historicalSummary.total_pnl_dollars} type="currency" />
              }
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">
              {isToday ? 'At Break Even' : 'Win Rate'}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              {isToday
                ? (summary?.breakeven_count ?? 0)
                : historicalSummary && historicalSummary.total_trades > 0
                  ? `${((historicalSummary.wins / historicalSummary.total_trades) * 100).toFixed(0)}%`
                  : '0%'
              }
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Pending Orders Grid - only show for today */}
      {isToday && (
        <div>
          <h2 className="text-2xl font-bold mb-4">Pending Orders</h2>
          {pendingOrders.length === 0 ? (
            <Card>
              <CardContent className="flex items-center justify-center h-32">
                <p className="text-muted-foreground">No pending orders</p>
              </CardContent>
            </Card>
          ) : (
            <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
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
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-2xl font-bold">Open Positions</h2>
            {openPositions.length > 0 && (
              <Button
                variant="destructive"
                onClick={() => setShowCloseAllConfirm(true)}
              >
                Close All
              </Button>
            )}
          </div>

          {openPositions.length === 0 ? (
            <Card>
              <CardContent className="flex items-center justify-center h-32">
                <p className="text-muted-foreground">No open positions</p>
              </CardContent>
            </Card>
          ) : (
            <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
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
      {displayedClosedPositions.length > 0 ? (
        <div>
          <h2 className="text-2xl font-bold mb-4">
            {isToday ? 'Closed Positions' : 'Trades'}
          </h2>
          <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
            {displayedClosedPositions.map((position) => (
              <PositionCard
                key={position.id}
                position={position}
                isClosed={true}
              />
            ))}
          </div>
        </div>
      ) : !isToday && (
        <div>
          <h2 className="text-2xl font-bold mb-4">Trades</h2>
          <Card>
            <CardContent className="flex items-center justify-center h-32">
              <p className="text-muted-foreground">No trades found for this date</p>
            </CardContent>
          </Card>
        </div>
      )}

      <ConfirmDialog
        open={showCloseAllConfirm}
        onOpenChange={setShowCloseAllConfirm}
        title="Close All Positions"
        description={`Are you sure you want to close all ${openPositions.length} open position${openPositions.length !== 1 ? 's' : ''}? This action cannot be undone.`}
        confirmText={`Close ${openPositions.length} Position${openPositions.length !== 1 ? 's' : ''}`}
        cancelText="Cancel"
        variant="destructive"
        onConfirm={handleCloseAll}
        loading={closingAll}
      />
    </div>
  )
}
