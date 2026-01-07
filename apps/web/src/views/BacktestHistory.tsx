import { useState, useEffect, useCallback } from 'react'
import { api } from '@/api/client'
import type { BacktestRun } from '@/api/types'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Trash2, BarChart3, Eye, CheckSquare } from 'lucide-react'
import { toast } from 'sonner'

// Format P&L with color
function PnLDisplay({ value, type = 'currency' }: { value: number; type?: 'currency' | 'percent' }) {
  const isPositive = value >= 0
  const color = isPositive ? 'text-green-500' : 'text-red-500'
  const formatted = type === 'currency'
    ? `$${Math.abs(value).toFixed(2)}`
    : `${Math.abs(value).toFixed(1)}%`
  return (
    <span className={color}>
      {isPositive ? '+' : '-'}{formatted}
    </span>
  )
}

export function BacktestHistory() {
  const [runs, setRuns] = useState<BacktestRun[]>([])
  const [loading, setLoading] = useState(true)
  const [selectedRuns, setSelectedRuns] = useState<Set<string>>(new Set())
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null)
  const [compareDialogOpen, setCompareDialogOpen] = useState(false)
  const [compareData, setCompareData] = useState<any[] | null>(null)
  const [detailRun, setDetailRun] = useState<BacktestRun | null>(null)
  const [detailTrades, setDetailTrades] = useState<any[]>([])

  const fetchRuns = useCallback(async () => {
    try {
      setLoading(true)
      const data = await api.getBacktestRuns(100)
      setRuns(data.runs)
    } catch (error) {
      console.error('Failed to fetch backtest runs:', error)
      toast.error('Failed to load backtest history')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchRuns()
  }, [fetchRuns])

  const handleDelete = async () => {
    if (!deleteTarget) return
    try {
      await api.deleteBacktestRun(deleteTarget)
      setDeleteDialogOpen(false)
      setDeleteTarget(null)
      await fetchRuns()
    } catch (error) {
      console.error('Failed to delete run:', error)
    }
  }

  const toggleSelect = (runId: string) => {
    const newSelected = new Set(selectedRuns)
    if (newSelected.has(runId)) {
      newSelected.delete(runId)
    } else if (newSelected.size < 10) {
      newSelected.add(runId)
    }
    setSelectedRuns(newSelected)
  }

  const handleCompare = async () => {
    if (selectedRuns.size < 2) {
      toast.error('Select at least 2 runs to compare')
      return
    }
    try {
      const data = await api.compareBacktestRuns(Array.from(selectedRuns))
      setCompareData(data.runs)
      setCompareDialogOpen(true)
    } catch (error) {
      console.error('Failed to compare runs:', error)
    }
  }

  const viewDetails = async (run: BacktestRun) => {
    setDetailRun(run)
    try {
      const data = await api.getBacktestRunTrades(run.id)
      setDetailTrades(data.trades)
    } catch (error) {
      console.error('Failed to load trades:', error)
      setDetailTrades([])
    }
  }

  const formatDate = (dateStr: string) => {
    return new Date(dateStr).toLocaleDateString('en-US', {
      month: 'short',
      day: 'numeric',
      year: 'numeric'
    })
  }

  const formatDateTime = (dateStr: string) => {
    return new Date(dateStr).toLocaleString('en-US', {
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit'
    })
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64">
        <div className="text-muted-foreground">Loading backtest history...</div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-2xl font-bold">Backtest History</h2>
          <p className="text-muted-foreground">
            View and compare past backtest runs
          </p>
        </div>
        {selectedRuns.size >= 2 && (
          <Button onClick={handleCompare}>
            <BarChart3 size={16} className="mr-2" />
            Compare {selectedRuns.size} Runs
          </Button>
        )}
      </div>

      {runs.length === 0 ? (
        <Card>
          <CardContent className="py-12 text-center text-muted-foreground">
            No backtest runs yet. Run a backtest with "Use Trading Profile" enabled to save runs.
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {runs.map((run) => (
            <Card
              key={run.id}
              className={`cursor-pointer transition-all ${
                selectedRuns.has(run.id)
                  ? 'border-blue-500 border-2 bg-blue-500/5'
                  : 'hover:border-blue-500/50'
              }`}
              onClick={() => toggleSelect(run.id)}
            >
              <CardContent className="py-4">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-4">
                    <div className="flex items-center justify-center w-6 h-6">
                      {selectedRuns.has(run.id) ? (
                        <CheckSquare className="text-blue-500" size={20} />
                      ) : (
                        <div className="w-5 h-5 border-2 border-muted-foreground/30 rounded" />
                      )}
                    </div>
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-medium">
                          {run.name || `${formatDate(run.date_range_start)} - ${formatDate(run.date_range_end)}`}
                        </span>
                        {run.profile_name && (
                          <Badge variant="secondary">{run.profile_name}</Badge>
                        )}
                        <Badge
                          variant={run.status === 'completed' ? 'default' : run.status === 'failed' ? 'destructive' : 'secondary'}
                        >
                          {run.status}
                        </Badge>
                      </div>
                      <div className="text-sm text-muted-foreground">
                        {formatDateTime(run.started_at)} | {run.ticker} | {run.quantity} contract(s)
                      </div>
                    </div>
                  </div>

                  {run.results && (
                    <div className="flex items-center gap-6">
                      <div className="text-right">
                        <div className="text-sm text-muted-foreground">P&L</div>
                        <div className="font-bold">
                          <PnLDisplay value={run.results.total_pnl_dollars} type="currency" />
                        </div>
                      </div>
                      <div className="text-right">
                        <div className="text-sm text-muted-foreground">Win Rate</div>
                        <div className="font-bold">{run.results.win_rate.toFixed(1)}%</div>
                      </div>
                      <div className="text-right">
                        <div className="text-sm text-muted-foreground">Trades</div>
                        <div className="font-bold">
                          {run.results.wins}W / {run.results.losses}L
                        </div>
                      </div>
                      <div className="text-right">
                        <div className="text-sm text-muted-foreground">PF</div>
                        <div className="font-bold">{run.results.profit_factor.toFixed(2)}</div>
                      </div>
                    </div>
                  )}

                  <div className="flex items-center gap-2">
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={(e) => {
                        e.stopPropagation()
                        viewDetails(run)
                      }}
                    >
                      <Eye size={16} />
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={(e) => {
                        e.stopPropagation()
                        setDeleteTarget(run.id)
                        setDeleteDialogOpen(true)
                      }}
                      className="text-red-500 hover:text-red-600"
                    >
                      <Trash2 size={16} />
                    </Button>
                  </div>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {/* Delete Confirmation Dialog */}
      <Dialog open={deleteDialogOpen} onOpenChange={setDeleteDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete Backtest Run</DialogTitle>
            <DialogDescription>
              This will permanently delete this backtest run and all associated trades.
              This action cannot be undone.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDeleteDialogOpen(false)}>
              Cancel
            </Button>
            <Button variant="destructive" onClick={handleDelete}>
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Compare Dialog */}
      <Dialog open={compareDialogOpen} onOpenChange={setCompareDialogOpen}>
        <DialogContent className="max-w-4xl">
          <DialogHeader>
            <DialogTitle>Run Comparison</DialogTitle>
          </DialogHeader>
          {compareData && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b">
                    <th className="text-left py-2">Run</th>
                    <th className="text-right py-2">Trades</th>
                    <th className="text-right py-2">Win Rate</th>
                    <th className="text-right py-2">P&L</th>
                    <th className="text-right py-2">Profit Factor</th>
                    <th className="text-right py-2">Max DD</th>
                  </tr>
                </thead>
                <tbody>
                  {compareData.map((run) => (
                    <tr key={run.id} className="border-b">
                      <td className="py-2">
                        <div className="font-medium">{run.name}</div>
                        {run.profile_name && (
                          <div className="text-xs text-muted-foreground">{run.profile_name}</div>
                        )}
                      </td>
                      <td className="text-right py-2">
                        {run.wins}W / {run.losses}L ({run.total_trades})
                      </td>
                      <td className="text-right py-2">{run.win_rate.toFixed(1)}%</td>
                      <td className="text-right py-2">
                        <PnLDisplay value={run.total_pnl_dollars} type="currency" />
                      </td>
                      <td className="text-right py-2">{run.profit_factor.toFixed(2)}</td>
                      <td className="text-right py-2 text-red-500">
                        -{run.max_drawdown_pct.toFixed(1)}%
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setCompareDialogOpen(false)}>
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Run Details Dialog */}
      <Dialog open={!!detailRun} onOpenChange={(open) => !open && setDetailRun(null)}>
        <DialogContent className="max-w-4xl max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {detailRun?.name || `Backtest ${detailRun?.date_range_start} - ${detailRun?.date_range_end}`}
            </DialogTitle>
          </DialogHeader>
          {detailRun && detailRun.results && (
            <div className="space-y-4">
              {/* Summary */}
              <div className="grid grid-cols-4 gap-4">
                <Card>
                  <CardContent className="py-3 text-center">
                    <div className="text-sm text-muted-foreground">Total P&L</div>
                    <div className="text-xl font-bold">
                      <PnLDisplay value={detailRun.results.total_pnl_dollars} type="currency" />
                    </div>
                  </CardContent>
                </Card>
                <Card>
                  <CardContent className="py-3 text-center">
                    <div className="text-sm text-muted-foreground">Win Rate</div>
                    <div className="text-xl font-bold">{detailRun.results.win_rate.toFixed(1)}%</div>
                  </CardContent>
                </Card>
                <Card>
                  <CardContent className="py-3 text-center">
                    <div className="text-sm text-muted-foreground">Profit Factor</div>
                    <div className="text-xl font-bold">{detailRun.results.profit_factor.toFixed(2)}</div>
                  </CardContent>
                </Card>
                <Card>
                  <CardContent className="py-3 text-center">
                    <div className="text-sm text-muted-foreground">Max Drawdown</div>
                    <div className="text-xl font-bold text-red-500">
                      -{detailRun.results.max_drawdown_pct.toFixed(1)}%
                    </div>
                  </CardContent>
                </Card>
              </div>

              {/* Trades */}
              {detailTrades.length > 0 && (
                <div>
                  <h4 className="font-semibold mb-2">Trades ({detailTrades.length})</h4>
                  <div className="max-h-64 overflow-y-auto border rounded">
                    <table className="w-full text-sm">
                      <thead className="bg-muted sticky top-0">
                        <tr>
                          <th className="text-left py-2 px-3">Time</th>
                          <th className="text-left py-2 px-3">Type</th>
                          <th className="text-right py-2 px-3">Strike</th>
                          <th className="text-right py-2 px-3">Entry</th>
                          <th className="text-right py-2 px-3">Exit</th>
                          <th className="text-left py-2 px-3">Reason</th>
                          <th className="text-right py-2 px-3">P&L</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detailTrades.map((trade, idx) => (
                          <tr key={trade.id || idx} className="border-t">
                            <td className="py-2 px-3 text-muted-foreground">
                              {new Date(trade.opened_at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })}
                            </td>
                            <td className="py-2 px-3">
                              <Badge variant={trade.option_type === 'call' ? 'default' : 'destructive'}>
                                {trade.option_type?.toUpperCase()}
                              </Badge>
                            </td>
                            <td className="text-right py-2 px-3">{trade.strike}</td>
                            <td className="text-right py-2 px-3">${trade.entry_option_price?.toFixed(2)}</td>
                            <td className="text-right py-2 px-3">${trade.exit_option_price?.toFixed(2)}</td>
                            <td className="py-2 px-3 text-muted-foreground">{trade.exit_reason}</td>
                            <td className="text-right py-2 px-3">
                              <PnLDisplay value={trade.option_pnl_dollars || 0} type="currency" />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setDetailRun(null)}>
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
