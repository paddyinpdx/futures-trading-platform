import { useEffect, useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { PositionCard } from '@/components/trading/PositionCard'
import { PendingOrderCard } from '@/components/trading/PendingOrderCard'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { api } from '@/api/client'

interface DashboardProps {
  onEditPendingOrder?: (order: any) => void
}

export function Dashboard({ onEditPendingOrder }: DashboardProps) {
  const { openPositions, closedPositions, pendingOrders, summary, loading, fetchAll } = usePositionsStore()
  const [showCloseAllConfirm, setShowCloseAllConfirm] = useState(false)
  const [closingAll, setClosingAll] = useState(false)

  useEffect(() => {
    // Fetch data on mount (Header handles global polling)
    fetchAll()
  }, [fetchAll])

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

  if (loading && openPositions.length === 0 && closedPositions.length === 0) {
    return (
      <div className="flex items-center justify-center h-64">
        <p className="text-muted-foreground">Loading positions...</p>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Stats Row */}
      <div className="grid gap-4 md:grid-cols-4">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Open Positions</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{summary?.open_count ?? 0}</div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Closed Today</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{summary?.closed_count ?? 0}</div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Total P&L</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              {summary && <PnLDisplay value={summary.total_pnl_dollars} type="currency" />}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">At Break Even</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{summary?.breakeven_count ?? 0}</div>
          </CardContent>
        </Card>
      </div>

      {/* Pending Orders Grid */}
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

      {/* Open Positions Grid */}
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

      {/* Closed Positions Grid */}
      {closedPositions.length > 0 && (
        <div>
          <h2 className="text-2xl font-bold mb-4">Closed Positions Today</h2>
          <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
            {closedPositions.map((position) => (
              <PositionCard
                key={position.id}
                position={position}
                isClosed={true}
              />
            ))}
          </div>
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
