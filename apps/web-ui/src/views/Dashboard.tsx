import { useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { PositionCard } from '@/components/trading/PositionCard'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { api } from '@/api/client'

export function Dashboard() {
  const { positions, pnl, loading, fetchPositions, fetchPnL } = usePositionsStore()

  useEffect(() => {
    fetchPositions()
    fetchPnL()

    // Refresh every 30 seconds
    const interval = setInterval(() => {
      fetchPositions()
      fetchPnL()
    }, 30000)

    return () => clearInterval(interval)
  }, [fetchPositions, fetchPnL])

  if (loading && positions.length === 0) {
    return (
      <div className="flex items-center justify-center h-64">
        <p className="text-muted-foreground">Loading positions...</p>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Stats Row */}
      <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Open Positions</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{pnl?.open_count ?? 0}</div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Total P&L</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              {pnl && <PnLDisplay value={pnl.total_pnl_dollars} type="currency" />}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">At Breakeven</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{pnl?.breakeven_count ?? 0}</div>
          </CardContent>
        </Card>
      </div>

      {/* Positions Grid */}
      <div>
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-2xl font-bold">Live Positions</h2>
          <div className="flex gap-2">
            {positions.length > 0 && (
              <Button
                variant="destructive"
                onClick={async () => {
                  await api.closeAllTrades()
                  fetchPositions()
                  fetchPnL()
                }}
              >
                Close All
              </Button>
            )}
            <Button onClick={() => { fetchPositions(); fetchPnL(); }}>
              Refresh
            </Button>
          </div>
        </div>

        {positions.length === 0 ? (
          <Card>
            <CardContent className="flex items-center justify-center h-32">
              <p className="text-muted-foreground">No open positions</p>
            </CardContent>
          </Card>
        ) : (
          <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
            {positions.map((position) => (
              <PositionCard
                key={position.id}
                position={position}
                onClose={() => {
                  fetchPositions()
                  fetchPnL()
                }}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
