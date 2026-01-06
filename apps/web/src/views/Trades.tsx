import { useEffect, useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { DirectionBadge } from '@/components/trading/DirectionBadge'
import { PriceSourceTooltip } from '@/components/trading/PriceSourceTooltip'
import { usePositionsStore } from '@/stores/usePositionsStore'
import type { Position } from '@/api/types'
import { api } from '@/api/client'
import { formatPrice, cn } from '@/lib/utils'
import { Info } from 'lucide-react'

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
  const { fetchAll } = usePositionsStore()
  const [selectedTrade, setSelectedTrade] = useState<Position | null>(null)
  const [showCloseConfirm, setShowCloseConfirm] = useState(false)
  const [closing, setClosing] = useState(false)
  const [historicalDate, setHistoricalDate] = useState<string>('')
  const [historicalTrades, setHistoricalTrades] = useState<Position[]>([])
  const [loadingHistorical, setLoadingHistorical] = useState(false)

  useEffect(() => {
    // Load most recent date with closed trades
    const loadRecentDate = async () => {
      try {
        // Get recent closed positions (last 30 days)
        const positions = await api.getHistoricalPositions()
        if (positions.length > 0) {
          // Extract the most recent date from closed_at timestamps
          const mostRecentDate = positions[0].closed_at?.split('T')[0]
          if (mostRecentDate) {
            setHistoricalDate(mostRecentDate)
          }
        }
      } catch (error) {
        console.error('Failed to load recent date:', error)
      }
    }
    loadRecentDate()
  }, [])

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
        // Sort by opened_at ascending (earliest first) for left-to-right chronological display
        trades.sort((a, b) => new Date(a.opened_at).getTime() - new Date(b.opened_at).getTime())
        setHistoricalTrades(trades)
        // Auto-select first trade (now the earliest one)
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

  const formatDateTime = (timestamp: string) => {
    const date = new Date(timestamp)
    const time = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true })

    // Get friendly date
    const now = new Date()
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
    const yesterday = new Date(today)
    yesterday.setDate(yesterday.getDate() - 1)
    const dateOnly = new Date(date.getFullYear(), date.getMonth(), date.getDate())

    let friendlyDate
    if (dateOnly.getTime() === today.getTime()) {
      friendlyDate = 'Today'
    } else if (dateOnly.getTime() === yesterday.getTime()) {
      friendlyDate = 'Yesterday'
    } else {
      friendlyDate = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
    }

    return `${friendlyDate} ${time}`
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

  const toTitleCase = (str: string) => {
    return str.replace(/_/g, ' ').replace(/\w\S*/g, (txt) => txt.charAt(0).toUpperCase() + txt.slice(1).toLowerCase())
  }

  const qualificationTags = selectedTrade ? formatTags(selectedTrade.tags) : null

  // Calculate daily P&L summary
  const dailySummary = historicalTrades.length > 0 ? {
    totalPnl: historicalTrades.reduce((sum, t) => sum + (t.pnl_dollars || 0), 0),
    wins: historicalTrades.filter(t => (t.pnl_dollars || 0) > 0).length,
    losses: historicalTrades.filter(t => (t.pnl_dollars || 0) < 0).length,
    trades: historicalTrades.length,
  } : null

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
                    {trade.ticker}{' '}
                    <span className={trade.option_type.toLowerCase() === 'put' ? 'text-red-500' : 'text-green-500'}>
                      {trade.option_type.toUpperCase()}
                    </span>
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {trade.closed_at ? (
                      <>{formatDateTime(trade.opened_at)} - {formatDateTime(trade.closed_at)} • {formatDuration(trade.opened_at, trade.closed_at)}</>
                    ) : (
                      <>{formatDateTime(trade.opened_at)} • {formatDuration(trade.opened_at, trade.closed_at)}</>
                    )}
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
                  <div className="text-lg font-bold">
                    <PnLDisplay value={trade.pnl_dollars} type="currency" />
                  </div>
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
        <div className="flex items-center gap-6">
          <h2 className="text-3xl font-bold">Historical Trades</h2>
          {dailySummary && (
            <div className="flex items-center gap-4 text-sm">
              <div className={cn(
                "text-2xl font-bold",
                dailySummary.totalPnl >= 0 ? "text-green-500" : "text-red-500"
              )}>
                {dailySummary.totalPnl >= 0 ? '+' : ''}{dailySummary.totalPnl.toLocaleString('en-US', { style: 'currency', currency: 'USD' })}
              </div>
              <div className="text-muted-foreground border-l border-border pl-4">
                <span className="text-green-500 font-medium">{dailySummary.wins}W</span>
                {' / '}
                <span className="text-red-500 font-medium">{dailySummary.losses}L</span>
                <span className="ml-2 text-xs">
                  ({dailySummary.trades > 0 ? Math.round((dailySummary.wins / dailySummary.trades) * 100) : 0}%)
                </span>
              </div>
            </div>
          )}
        </div>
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

      {/* Trades List */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* List Column */}
        <div className="space-y-2">
          <div className="space-y-2 max-h-[800px] overflow-y-auto p-1">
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
                  <p className="text-muted-foreground">Select a date to view trades</p>
                </CardContent>
              </Card>
            )}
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
                {/* P&L Summary */}
                <div className="grid grid-cols-3 gap-4 text-center text-sm pb-4 border-b border-border">
                  <div>
                    <div className="text-xs text-muted-foreground mb-1">Gain (Loss)</div>
                    <div className="text-2xl font-bold">
                      <PnLDisplay value={selectedTrade.pnl_dollars} type="currency" />
                    </div>
                    <div className="text-xs">
                      <PnLDisplay value={selectedTrade.pnl_pct} type="percent" />
                    </div>
                  </div>
                  <div>
                    <div className="text-xs text-muted-foreground mb-1">Peak P&L</div>
                    <div className="text-2xl font-bold">
                      <PnLDisplay
                        value={selectedTrade.peak_pnl_dollars}
                        type="currency"
                      />
                    </div>
                    <div className="text-xs text-green-500">
                      <PnLDisplay value={selectedTrade.peak_pnl_pct} type="percent" />
                    </div>
                  </div>
                  <div>
                    <div className="text-xs text-muted-foreground mb-1">Max Drawdown</div>
                    <div className="text-2xl font-bold">
                      <PnLDisplay
                        value={selectedTrade.max_drawdown_dollars}
                        type="currency"
                      />
                    </div>
                    <div className="text-xs text-red-500">
                      <PnLDisplay value={selectedTrade.max_drawdown_pct} type="percent" />
                    </div>
                  </div>
                </div>

                {/* Signal Section */}
                <div className="space-y-3 text-sm pb-4 border-b border-border">
                  <div className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">Signal</div>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-3">
                    <div>
                      <div className="text-muted-foreground">Confidence</div>
                      <div className="flex items-center gap-1.5">
                        {/* Raw Confidence */}
                        <span
                          className={cn(
                            "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                            (selectedTrade.raw_confidence ?? 0) >= 75 && "bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30",
                            (selectedTrade.raw_confidence ?? 0) >= 50 && (selectedTrade.raw_confidence ?? 0) < 75 && "bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 border-yellow-500/30",
                            (selectedTrade.raw_confidence ?? 0) < 50 && "bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30"
                          )}
                        >
                          {selectedTrade.raw_confidence}%
                        </span>

                        {/* Arrow */}
                        <span
                          className={cn(
                            "text-xs font-bold",
                            (selectedTrade.qualified_confidence ?? 0) > (selectedTrade.raw_confidence ?? 0) && "text-green-500",
                            (selectedTrade.qualified_confidence ?? 0) < (selectedTrade.raw_confidence ?? 0) && "text-red-500",
                            (selectedTrade.qualified_confidence ?? 0) === (selectedTrade.raw_confidence ?? 0) && "text-gray-500"
                          )}
                        >
                          →
                        </span>

                        {/* Qualified Confidence */}
                        <span
                          className={cn(
                            "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                            (selectedTrade.qualified_confidence ?? 0) >= 75 && "bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30",
                            (selectedTrade.qualified_confidence ?? 0) >= 50 && (selectedTrade.qualified_confidence ?? 0) < 75 && "bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 border-yellow-500/30",
                            (selectedTrade.qualified_confidence ?? 0) < 50 && "bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30"
                          )}
                        >
                          {selectedTrade.qualified_confidence ?? 0}%
                        </span>

                        {/* Info Icon with Tooltip */}
                        {selectedTrade.qualification_details && (
                          <Tooltip delayDuration={0}>
                            <TooltipTrigger asChild>
                              <span className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-blue-500/20 text-blue-600 cursor-pointer">
                                <Info className="w-3 h-3" />
                              </span>
                            </TooltipTrigger>
                            <TooltipContent className="max-w-xs bg-blue-500 text-white border-blue-600">
                              {typeof qualificationTags === 'string' ? (
                                <p className="text-sm">{qualificationTags}</p>
                              ) : qualificationTags ? (
                                <div className="space-y-1">
                                  <p className="font-semibold text-xs mb-2">Qualification Tags:</p>
                                  {qualificationTags.map((tag, idx) => (
                                    <div key={idx} className="text-xs">
                                      <span className="font-medium capitalize">{tag.name}</span>
                                      {tag.details && <span className="ml-1">({tag.details})</span>}
                                    </div>
                                  ))}
                                </div>
                              ) : (
                                <p className="text-sm">No qualification applied</p>
                              )}
                            </TooltipContent>
                          </Tooltip>
                        )}
                      </div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Direction</div>
                      <div className="font-medium">
                        <DirectionBadge
                          direction={selectedTrade.option_type.toLowerCase() === 'call' ? 'bullish' : 'bearish'}
                        />
                      </div>
                    </div>
                  </div>
                </div>

                {/* Entry Section */}
                <div className="space-y-3 text-sm pb-4 border-b border-border">
                  <div className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">Entry</div>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-3">
                    <div>
                      <div className="text-muted-foreground">Ticker</div>
                      <div className="font-medium">{selectedTrade.ticker}</div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Type</div>
                      <div className={`font-medium ${selectedTrade.option_type.toLowerCase() === 'put' ? 'text-red-500' : 'text-green-500'}`}>
                        {selectedTrade.option_type.toUpperCase()}
                      </div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Strike</div>
                      <div className="font-medium">${formatPrice(selectedTrade.strike)}</div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Underlying Price</div>
                      <div className="font-medium">${formatPrice(selectedTrade.entry_price)}</div>
                    </div>
                    <div>
                      <div className="text-muted-foreground flex items-center">
                        Option Price
                        <PriceSourceTooltip
                          source={selectedTrade.entry_quote_source}
                          price={selectedTrade.entry_option_price}
                          label="Entry"
                        />
                      </div>
                      <div className="font-medium">${formatPrice(selectedTrade.entry_option_price)}</div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Time</div>
                      <div className="font-medium">{formatDateTime(selectedTrade.opened_at)}</div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">IV</div>
                      <div className="font-medium">
                        {selectedTrade.entry_iv ? `${selectedTrade.entry_iv.toFixed(1)}%` : 'N/A'}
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
                        {selectedTrade.entry_delta ? (
                          <span className="flex items-center gap-1">
                            {selectedTrade.entry_delta.toFixed(3)}
                            {selectedTrade.closed_at && (() => {
                              const finalDelta = selectedTrade.option_type === 'call' ? 1.0 : -1.0
                              const changePct = ((finalDelta - selectedTrade.entry_delta) / Math.abs(selectedTrade.entry_delta)) * 100
                              return (
                                <span className={`text-xs ${changePct > 0 ? 'text-green-500' : 'text-red-500'}`}>
                                  {changePct > 0 ? '+' : ''}{changePct.toFixed(1)}%
                                </span>
                              )
                            })()}
                          </span>
                        ) : (
                          'N/A'
                        )}
                      </div>
                    </div>
                  </div>
                </div>

                {/* Exit Section (only if closed) */}
                {selectedTrade.closed_at && (
                  <div className="space-y-3 text-sm pb-4 border-b border-border">
                    <div className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">Exit</div>
                    <div className="grid grid-cols-2 gap-x-4 gap-y-3">
                      <div>
                        <div className="text-muted-foreground flex items-center">
                          Option Price
                          <PriceSourceTooltip
                            source={selectedTrade.exit_quote_source}
                            price={selectedTrade.exit_option_price ?? 0}
                            label="Exit"
                          />
                        </div>
                        <div className="font-medium">
                          {selectedTrade.exit_option_price && selectedTrade.entry_option_price ? (
                            <span className="flex items-center gap-1">
                              ${formatPrice(selectedTrade.exit_option_price)}
                              <span className={`text-xs ${
                                selectedTrade.exit_option_price > selectedTrade.entry_option_price ? 'text-green-500' : 'text-red-500'
                              }`}>
                                {selectedTrade.exit_option_price > selectedTrade.entry_option_price ? '+' : ''}
                                {(((selectedTrade.exit_option_price - selectedTrade.entry_option_price) / selectedTrade.entry_option_price) * 100).toFixed(1)}%
                              </span>
                            </span>
                          ) : (
                            `$${formatPrice(selectedTrade.exit_option_price ?? 0)}`
                          )}
                        </div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">Underlying Price</div>
                        <div className="font-medium">
                          {selectedTrade.exit_price && selectedTrade.entry_price ? (
                            <span className="flex items-center gap-1">
                              ${formatPrice(selectedTrade.exit_price)}
                              <span className={`text-xs ${
                                selectedTrade.exit_price > selectedTrade.entry_price ? 'text-green-500' : 'text-red-500'
                              }`}>
                                {selectedTrade.exit_price > selectedTrade.entry_price ? '+' : ''}
                                {(((selectedTrade.exit_price - selectedTrade.entry_price) / selectedTrade.entry_price) * 100).toFixed(1)}%
                              </span>
                            </span>
                          ) : selectedTrade.exit_price ? (
                            `$${formatPrice(selectedTrade.exit_price)}`
                          ) : (
                            'N/A'
                          )}
                        </div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">Time</div>
                        <div className="font-medium">
                          {formatDateTime(selectedTrade.closed_at)} • {formatDuration(selectedTrade.opened_at, selectedTrade.closed_at)}
                        </div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">Exit Reason</div>
                        <div className="font-medium">{toTitleCase(selectedTrade.exit_reason || 'Manual')}</div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">IV</div>
                        <div className="font-medium">
                          {selectedTrade.exit_iv && selectedTrade.entry_iv ? (
                            <span className="flex items-center gap-1">
                              {selectedTrade.exit_iv.toFixed(1)}%
                              <span className={`text-xs ${
                                selectedTrade.exit_iv > selectedTrade.entry_iv ? 'text-green-500' : 'text-red-500'
                              }`}>
                                {selectedTrade.exit_iv > selectedTrade.entry_iv ? '+' : ''}
                                {(((selectedTrade.exit_iv - selectedTrade.entry_iv) / selectedTrade.entry_iv) * 100).toFixed(1)}%
                              </span>
                            </span>
                          ) : selectedTrade.exit_iv ? (
                            `${selectedTrade.exit_iv.toFixed(1)}%`
                          ) : (
                            'N/A'
                          )}
                        </div>
                      </div>
                      <div>
                        <div className="text-muted-foreground">Gamma</div>
                        <div className="font-medium">
                          {selectedTrade.exit_gamma && selectedTrade.entry_gamma ? (
                            <span className="flex items-center gap-1">
                              {selectedTrade.exit_gamma.toFixed(4)}
                              <span className={`text-xs ${
                                selectedTrade.exit_gamma > selectedTrade.entry_gamma ? 'text-green-500' : 'text-red-500'
                              }`}>
                                {selectedTrade.exit_gamma > selectedTrade.entry_gamma ? '+' : ''}
                                {(((selectedTrade.exit_gamma - selectedTrade.entry_gamma) / selectedTrade.entry_gamma) * 100).toFixed(1)}%
                              </span>
                            </span>
                          ) : selectedTrade.exit_gamma ? (
                            selectedTrade.exit_gamma.toFixed(4)
                          ) : (
                            'N/A'
                          )}
                        </div>
                      </div>
                    </div>
                  </div>
                )}

                {/* Management Section */}
                <div className="space-y-3 text-sm">
                  <div className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">Management</div>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-3">
                    <div>
                      <div className="text-muted-foreground">Mode</div>
                      <div className="font-medium">{toTitleCase(selectedTrade.management_mode)}</div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Profit Target</div>
                      <div className="font-medium">
                        {selectedTrade.profit_target_option_price
                          ? `$${selectedTrade.profit_target_option_price.toFixed(2)}`
                          : selectedTrade.spx_profit_target
                          ? `$${selectedTrade.spx_profit_target.toFixed(2)} SPX`
                          : selectedTrade.profit_target
                          ? `${selectedTrade.profit_target}%`
                          : 'None'}
                      </div>
                    </div>
                    <div>
                      <div className="text-muted-foreground">Stop Loss</div>
                      <div
                        className={`font-medium ${
                          selectedTrade.breakeven_triggered ? 'text-blue-500' : 'text-red-500'
                        }`}
                      >
                        {selectedTrade.stop_loss_option_price
                          ? `$${selectedTrade.stop_loss_option_price.toFixed(2)}`
                          : selectedTrade.spx_stop_loss
                          ? `$${selectedTrade.spx_stop_loss.toFixed(2)} SPX`
                          : selectedTrade.breakeven_triggered
                          ? 'BE'
                          : selectedTrade.stop_loss
                          ? `-${selectedTrade.stop_loss}%`
                          : 'None'}
                      </div>
                    </div>
                  </div>
                </div>

                {/* Close Button (if open) */}
                {!selectedTrade.closed_at && (
                  <Button
                    variant="destructive"
                    className="w-full mt-4"
                    onClick={() => setShowCloseConfirm(true)}
                  >
                    Close Position
                  </Button>
                )}

                {/* Trade ID in lower right corner */}
                <div
                  className="absolute bottom-3 right-4 text-[10px] text-muted-foreground/60 cursor-pointer hover:text-muted-foreground transition-colors"
                  onClick={(e) => {
                    e.stopPropagation()
                    navigator.clipboard.writeText(selectedTrade.id)
                  }}
                  title="Click to copy full ID"
                >
                  ID: {selectedTrade.id.substring(0, 8)}
                </div>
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
