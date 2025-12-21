import { useEffect, useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { DirectionBadge } from '@/components/trading/DirectionBadge'
import { usePositionsStore } from '@/stores/usePositionsStore'
import type { Position } from '@/api/types'
import { api } from '@/api/client'
import { formatPrice } from '@/lib/utils'

// Format tags for tooltip display
const formatTags = (tags: string | null | undefined) => {
  if (!tags) return 'No qualification applied'

  const tagList = tags.split(',').map(tag => {
    const [name, ...rest] = tag.trim().split(':')
    return {
      name: name.replace(/_/g, ' '),
      details: rest.join(':')
    }
  })

  return tagList
}

export function Trades() {
  const { openPositions, closedPositions, fetchAll } = usePositionsStore()
  const [selectedTrade, setSelectedTrade] = useState<Position | null>(null)
  const [showCloseConfirm, setShowCloseConfirm] = useState(false)
  const [closing, setClosing] = useState(false)
  const [historicalDate, setHistoricalDate] = useState<string>('')
  const [historicalTrades, setHistoricalTrades] = useState<Position[]>([])
  const [loadingHistorical, setLoadingHistorical] = useState(false)

  // Today's trades (open + closed from today)
  const todaysTrades = [...openPositions, ...closedPositions].sort((a, b) => {
    return new Date(b.opened_at).getTime() - new Date(a.opened_at).getTime()
  })

  useEffect(() => {
    fetchAll()

    // Load most recent historical date
    const loadRecentDate = async () => {
      try {
        const reports = await api.getReports()
        if (reports.length > 0) {
          // Reports are ordered by date desc, so first one is most recent
          setHistoricalDate(reports[0].report_date)
        }
      } catch (error) {
        console.error('Failed to load recent date:', error)
      }
    }
    loadRecentDate()

    // Refresh every 30 seconds
    const interval = setInterval(() => {
      fetchAll()
    }, 30000)

    return () => clearInterval(interval)
  }, [fetchAll])

  // Load historical trades when date changes
  useEffect(() => {
    const loadHistorical = async () => {
      if (!historicalDate) {
        setHistoricalTrades([])
        return
      }

      setLoadingHistorical(true)
      try {
        const trades = await api.getHistoricalPositions(historicalDate)
        setHistoricalTrades(trades)
        // Auto-select first trade
        if (trades.length > 0) {
          setSelectedTrade(trades[0])
        }
      } catch (error) {
        console.error('Failed to load historical trades:', error)
        setHistoricalTrades([])
      } finally {
        setLoadingHistorical(false)
      }
    }

    loadHistorical()
  }, [historicalDate])

  const handleClose = async (tradeId: string) => {
    setClosing(true)
    try {
      await api.closeTrade(tradeId)
      fetchAll()
      setSelectedTrade(null)
    } catch (error) {
      console.error('Failed to close trade:', error)
    } finally {
      setClosing(false)
    }
  }

  const formatTime = (timestamp: string) => {
    const date = new Date(timestamp)
    return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true })
  }

  const formatDuration = (startTime: string, endTime?: string) => {
    const start = new Date(startTime)
    const end = endTime ? new Date(endTime) : new Date()
    const diffMs = end.getTime() - start.getTime()

    const hours = Math.floor(diffMs / (1000 * 60 * 60))
    const minutes = Math.floor((diffMs % (1000 * 60 * 60)) / (1000 * 60))

    if (hours > 0) {
      return `${hours}h ${minutes}m`
    }
    return `${minutes}m`
  }

  const qualificationTags = selectedTrade ? formatTags(selectedTrade.tags) : null

  // Helper function to render trade list
  const renderTradeList = (trades: Position[], showEmpty: boolean = true) => {
    if (trades.length === 0 && showEmpty) {
      return (
        <Card>
          <CardContent className="flex items-center justify-center h-32">
            <p className="text-muted-foreground">No trades</p>
          </CardContent>
        </Card>
      )
    }

    return trades.map((trade) => {
      const direction = trade.option_type.toLowerCase() === 'call' ? 'bullish' : 'bearish'
      const isOpen = !trade.closed_at
      const isSelected = selectedTrade?.id === trade.id

      return (
        <Card
          key={trade.id}
          className={`cursor-pointer transition-all hover:shadow-md relative ${
            isSelected ? 'ring-2 ring-primary' : ''
          }`}
          onClick={() => setSelectedTrade(trade)}
        >
          <CardContent className="p-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-3">
                <DirectionBadge direction={direction} />
                <div>
                  <div className="font-semibold">
                    {trade.ticker} {trade.option_type.toUpperCase()}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {formatTime(trade.opened_at)} • {formatDuration(trade.opened_at, trade.closed_at)}
                  </div>
                </div>
              </div>
              <div className="flex items-center gap-2">
                {trade.price_source === 'simulated' ? (
                  <Badge variant="default" className="bg-blue-500/20 text-blue-500 border-blue-500/30">
                    SIM
                  </Badge>
                ) : (
                  <Badge variant="default" className="bg-green-500/20 text-green-500 border-green-500/30">
                    LIVE
                  </Badge>
                )}
                <Badge
                  variant="default"
                  className={
                    trade.schwab_account === 'Demo'
                      ? 'bg-yellow-500/20 text-yellow-600 border-yellow-500/30'
                      : 'bg-blue-500/20 text-blue-600 border-blue-500/30'
                  }
                >
                  {trade.schwab_account}
                </Badge>
                {isOpen && (
                  <Badge variant="default" className="bg-green-500/20 text-green-500 border-green-500/30">
                    Open
                  </Badge>
                )}
                {trade.is_live && (
                  <Badge variant="default" className="bg-orange-500/20 text-orange-500 border-orange-500/30">
                    LIVE
                  </Badge>
                )}
                <div className="text-right">
                  <PnLDisplay value={trade.pnl_pct} type="percent" />
                </div>
              </div>
            </div>
          </CardContent>
        </Card>
      )
    })
  }

  return (
    <TooltipProvider>
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-3xl font-bold">Trade History</h2>
      </div>

      {/* Trades List */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* List Column */}
        <div className="space-y-6">
          {/* Today's Trades Section */}
          <div className="space-y-2">
            <h3 className="text-lg font-semibold mb-3">Today's Trades ({todaysTrades.length})</h3>
            <div className="space-y-2 max-h-[400px] overflow-y-auto p-1">
              {renderTradeList(todaysTrades)}
            </div>
          </div>

          {/* Historical Trades Section */}
          <div className="space-y-2">
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-lg font-semibold">Historical Trades</h3>
              <div className="flex items-center gap-2">
                <label htmlFor="trade-date" className="text-sm text-muted-foreground">
                  Date:
                </label>
                <div className="relative">
                  <input
                    id="trade-date"
                    type="date"
                    value={historicalDate}
                    onChange={(e) => setHistoricalDate(e.target.value)}
                    max={new Date().toISOString().split('T')[0]}
                    className="px-3 py-1.5 pr-8 border border-border rounded-md bg-background text-sm w-40 cursor-pointer"
                    placeholder="Select date"
                  />
                  <svg
                    className="absolute right-2 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground pointer-events-none"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z"
                    />
                  </svg>
                </div>
              </div>
            </div>
            <div className="space-y-2 max-h-[400px] overflow-y-auto p-1">
              {loadingHistorical ? (
                <Card>
                  <CardContent className="flex items-center justify-center h-32">
                    <p className="text-muted-foreground">Loading...</p>
                  </CardContent>
                </Card>
              ) : historicalDate ? (
                renderTradeList(historicalTrades)
              ) : (
                <Card>
                  <CardContent className="flex items-center justify-center h-32">
                    <p className="text-muted-foreground">Select a date to view historical trades</p>
                  </CardContent>
                </Card>
              )}
            </div>
          </div>
        </div>

        {/* Details Column */}
        <div className="sticky top-0">
          {selectedTrade ? (
            <Card className="relative">
              <CardHeader>
                <div className="flex items-center justify-between">
                  <CardTitle>Trade Details</CardTitle>
                  <div className="flex items-center gap-2">
                    {selectedTrade.price_source === 'simulated' ? (
                      <Badge variant="default" className="bg-blue-500/20 text-blue-500 border-blue-500/30">
                        SIM
                      </Badge>
                    ) : (
                      <Badge variant="default" className="bg-green-500/20 text-green-500 border-green-500/30">
                        LIVE
                      </Badge>
                    )}
                    <Badge
                      variant="default"
                      className={
                        selectedTrade.schwab_account === 'Demo'
                          ? 'bg-yellow-500/20 text-yellow-600 border-yellow-500/30'
                          : 'bg-blue-500/20 text-blue-600 border-blue-500/30'
                      }
                    >
                      {selectedTrade.schwab_account}
                    </Badge>
                    {!selectedTrade.closed_at && (
                      <Badge variant="default" className="bg-green-500/20 text-green-500 border-green-500/30">
                        Open
                      </Badge>
                    )}
                    {selectedTrade.is_live && (
                      <Badge variant="default" className="bg-orange-500/20 text-orange-500 border-orange-500/30">
                        LIVE
                      </Badge>
                    )}
                    {selectedTrade.breakeven_triggered && (
                      <Badge variant="default" className="bg-blue-500/20 text-blue-500 border-blue-500/30">
                        BE
                      </Badge>
                    )}
                    <DirectionBadge
                      direction={selectedTrade.option_type.toLowerCase() === 'call' ? 'bullish' : 'bearish'}
                    />
                  </div>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                {/* P&L Display */}
                <div className="bg-muted rounded-md p-4 text-center">
                  <div className="text-3xl font-bold mb-1">
                    <PnLDisplay value={selectedTrade.pnl_dollars} type="currency" />
                  </div>
                  <div className="text-sm text-muted-foreground">
                    <PnLDisplay value={selectedTrade.pnl_pct} type="percent" />
                  </div>
                </div>

                {/* Peak & Drawdown */}
                <div className="grid grid-cols-2 gap-4 text-sm">
                  <div className="bg-muted rounded-md p-3">
                    <div className="text-muted-foreground mb-1">Peak P&L</div>
                    <div className="font-semibold text-green-500">
                      <PnLDisplay value={selectedTrade.peak_pnl_pct} type="percent" />
                    </div>
                  </div>
                  <div className="bg-muted rounded-md p-3">
                    <div className="text-muted-foreground mb-1">Max Drawdown</div>
                    <div className="font-semibold text-red-500">
                      <PnLDisplay value={selectedTrade.max_drawdown_pct} type="percent" />
                    </div>
                  </div>
                </div>

                {/* Basic Info */}
                <div className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm">
                  <div>
                    <div className="text-muted-foreground">Ticker</div>
                    <div className="font-medium">{selectedTrade.ticker}</div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Type</div>
                    <div className="font-medium">{selectedTrade.option_type.toUpperCase()}</div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Strike</div>
                    <div className="font-medium">${formatPrice(selectedTrade.strike)}</div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Duration</div>
                    <div className="font-medium">
                      {formatDuration(selectedTrade.opened_at, selectedTrade.closed_at)}
                    </div>
                  </div>
                </div>

                {/* Entry Section */}
                <div className="bg-muted rounded-md p-3 space-y-2">
                  <div className="text-sm font-semibold text-muted-foreground mb-2">Entry</div>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                    <div>
                      <div className="text-muted-foreground">SPX Price</div>
                      <div className="font-medium">${formatPrice(selectedTrade.entry_price)}</div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Option Price</div>
                      <div className="font-medium">${formatPrice(selectedTrade.entry_option_price)}</div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">IV</div>
                      <div className="font-medium">
                        {selectedTrade.entry_iv ? `${(selectedTrade.entry_iv * 100).toFixed(1)}%` : 'N/A'}
                      </div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Gamma</div>
                      <div className="font-medium">
                        {selectedTrade.entry_gamma ? selectedTrade.entry_gamma.toFixed(4) : 'N/A'}
                      </div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Delta</div>
                      <div className="font-medium">
                        {selectedTrade.entry_delta ? selectedTrade.entry_delta.toFixed(3) : 'N/A'}
                      </div>
                    </div>
                  </div>
                </div>

                {/* Exit/Current Section */}
                <div className="bg-muted rounded-md p-3 space-y-2">
                  <div className="text-sm font-semibold text-muted-foreground mb-2">
                    {selectedTrade.closed_at ? 'Exit' : 'Current'}
                  </div>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                    <div>
                      <div className="text-muted-foreground">SPX Price</div>
                      <div className="font-medium">
                        {selectedTrade.exit_price ? `$${formatPrice(selectedTrade.exit_price)}` : 'N/A'}
                      </div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Option Price</div>
                      <div className="font-medium">
                        $
                        {formatPrice(
                          selectedTrade.closed_at
                            ? selectedTrade.exit_option_price ?? 0
                            : selectedTrade.current_option_price ?? 0
                        )}
                      </div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">IV</div>
                      <div className="font-medium">
                        {selectedTrade.exit_iv ? `${(selectedTrade.exit_iv * 100).toFixed(1)}%` : 'N/A'}
                      </div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Gamma</div>
                      <div className="font-medium">
                        {selectedTrade.exit_gamma ? selectedTrade.exit_gamma.toFixed(4) : 'N/A'}
                      </div>
                    </div>
                  </div>
                </div>

                {/* Management Info */}
                <div className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm">
                  <div>
                    <div className="text-muted-foreground">Confidence</div>
                    <div className="font-medium flex items-center gap-1">
                      <span>{selectedTrade.original_confidence}%</span>
                      <Tooltip delayDuration={0}>
                        <TooltipTrigger asChild>
                          <span
                            className={`cursor-pointer ${
                              selectedTrade.confidence > selectedTrade.original_confidence
                                ? 'text-green-500'
                                : selectedTrade.confidence < selectedTrade.original_confidence
                                ? 'text-red-500'
                                : 'text-blue-500'
                            }`}
                          >
                            {selectedTrade.confidence > selectedTrade.original_confidence
                              ? '↑'
                              : selectedTrade.confidence < selectedTrade.original_confidence
                              ? '↓'
                              : '•'}
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className="max-w-xs bg-blue-500 text-black border-blue-600">
                          {typeof qualificationTags === 'string' ? (
                            <p className="text-sm">{qualificationTags}</p>
                          ) : qualificationTags ? (
                            <div className="space-y-1">
                              <p className="font-semibold text-xs mb-2">Qualification Tags:</p>
                              {qualificationTags.map((tag, idx) => (
                                <div key={idx} className="text-xs">
                                  <span className="font-medium capitalize">{tag.name}</span>
                                  {tag.details && <span className="text-white ml-1">({tag.details})</span>}
                                </div>
                              ))}
                            </div>
                          ) : (
                            <p className="text-sm">No qualification applied</p>
                          )}
                        </TooltipContent>
                      </Tooltip>
                      <span>{selectedTrade.confidence}%</span>
                    </div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Mode</div>
                    <div className="font-medium">{selectedTrade.management_mode}</div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Profit Target</div>
                    <div className="font-medium">
                      {selectedTrade.profit_target ? `${selectedTrade.profit_target}%` : 'None'}
                    </div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Stop Loss</div>
                    <div
                      className={`font-medium ${
                        selectedTrade.breakeven_triggered ? 'text-blue-500' : 'text-red-500'
                      }`}
                    >
                      {selectedTrade.breakeven_triggered
                        ? 'BE (0%)'
                        : selectedTrade.stop_loss
                        ? `-${selectedTrade.stop_loss}%`
                        : 'None'}
                    </div>
                  </div>
                </div>

                {/* Exit Reason (if closed) */}
                {selectedTrade.closed_at && (
                  <div className="bg-muted rounded-md p-3 text-sm">
                    <div className="text-muted-foreground mb-1">Exit Reason</div>
                    <div className="font-medium">{selectedTrade.exit_reason || 'Manual'}</div>
                  </div>
                )}

                {/* Close Button (if open) */}
                {!selectedTrade.closed_at && (
                  <Button
                    variant="destructive"
                    className="w-full"
                    onClick={() => setShowCloseConfirm(true)}
                  >
                    Close Position
                  </Button>
                )}
              </CardContent>
            </Card>
          ) : (
            <Card>
              <CardContent className="flex items-center justify-center h-64">
                <p className="text-muted-foreground">Select a trade to view details</p>
              </CardContent>
            </Card>
          )}
        </div>
      </div>

      {/* Close Confirmation Dialog */}
      {selectedTrade && (
        <ConfirmDialog
          open={showCloseConfirm}
          onOpenChange={setShowCloseConfirm}
          title="Close Position"
          description={`Are you sure you want to close this ${selectedTrade.option_type.toUpperCase()} position? Current P&L: ${
            selectedTrade.pnl_pct > 0 ? '+' : ''
          }${selectedTrade.pnl_pct.toFixed(1)}%`}
          confirmText="Close Position"
          cancelText="Keep Open"
          variant="destructive"
          onConfirm={() => handleClose(selectedTrade.id)}
          loading={closing}
        />
      )}
    </div>
    </TooltipProvider>
  )
}
