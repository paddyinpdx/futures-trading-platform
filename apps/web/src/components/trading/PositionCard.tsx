import { useState, useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { PnLDisplay } from './PnLDisplay'
import { DirectionBadge } from './DirectionBadge'
import { SPXTargetStopEditor } from './SPXTargetStopEditor'
import { PriceSourceTooltip } from './PriceSourceTooltip'
import { formatPrice } from '@/lib/utils'
import type { Position } from '@/api/types'
import { api } from '@/api/client'
import { AlertTriangle } from 'lucide-react'

// Calculate points change for futures (whole dollar change)
function calculatePoints(entryPrice: number, currentPrice: number, direction: string): number {
  const points = currentPrice - entryPrice
  // For SHORT positions, invert the sign (gain when price drops)
  return direction === 'bearish' ? -points : points
}

// Format points with sign
function formatPoints(points: number): string {
  const sign = points >= 0 ? '+' : ''
  return `${sign}${points.toFixed(1)} pts`
}

interface PositionCardProps {
  position: Position
  onClose?: () => void
  isClosed?: boolean
}

function formatDuration(startTime: string, endTime?: string): string {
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

function formatTime(timestamp: string): string {
  const date = new Date(timestamp)
  return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true })
}

function formatExitReason(reason: string): string {
  if (!reason) return 'Manual'
  // Replace underscores with spaces and use title case
  return reason
    .split('_')
    .map(word => word.charAt(0).toUpperCase() + word.slice(1).toLowerCase())
    .join(' ')
}

// Helper function to calculate minutes until market close (4 PM ET)
function getMinutesToClose(): number {
  const now = new Date()
  const et = new Date(now.toLocaleString('en-US', { timeZone: 'America/New_York' }))
  const marketClose = new Date(et)
  marketClose.setHours(16, 0, 0, 0) // 4 PM ET

  const diffMs = marketClose.getTime() - et.getTime()
  return Math.floor(diffMs / (1000 * 60))
}

export function PositionCard({ position, onClose, isClosed = false }: PositionCardProps) {
  const [showCloseConfirm, setShowCloseConfirm] = useState(false)
  const [closing, setClosing] = useState(false)
  const [showSPXEditor, setShowSPXEditor] = useState(false)
  const [spxEditorMode, setSPXEditorMode] = useState<'target' | 'stop'>('target')
  const [priceAge, setPriceAge] = useState(0)
  const [minutesToClose, setMinutesToClose] = useState(getMinutesToClose())

  // Determine if this is an option or a direct instrument (futures/stocks)
  const isOption = position.instrument_type === 'option' || !position.instrument_type  // Default to option for backwards compatibility

  // Update price age every second for open positions
  useEffect(() => {
    if (isClosed || !position.price_updated_at) return

    const updateAge = () => {
      const priceUpdateTime = new Date(position.price_updated_at!)
      const elapsed = Math.floor((new Date().getTime() - priceUpdateTime.getTime()) / 1000)
      setPriceAge(elapsed)
    }

    // Initial update
    updateAge()

    // Update every second
    const interval = setInterval(updateAge, 1000)

    return () => clearInterval(interval)
  }, [isClosed, position.price_updated_at])

  // Update minutes to close every minute for open positions
  useEffect(() => {
    if (isClosed) return

    const updateMinutes = () => {
      setMinutesToClose(getMinutesToClose())
    }

    // Update every minute
    const interval = setInterval(updateMinutes, 60000)

    return () => clearInterval(interval)
  }, [isClosed])

  // Format price age as friendly duration
  const formatPriceAge = (seconds: number): string => {
    if (seconds < 60) return `${seconds}s ago`
    const minutes = Math.floor(seconds / 60)
    if (minutes < 60) return `${minutes}m ago`
    const hours = Math.floor(minutes / 60)
    const mins = minutes % 60
    return `${hours}h ${mins}m ago`
  }

  // Direction: for options, derive from option_type; for futures/stocks, use direction field
  const direction = isOption && position.option_type
    ? (position.option_type.toLowerCase() === 'call' ? 'bullish' : 'bearish')
    : position.direction
  const duration = isClosed ? formatDuration(position.opened_at, position.closed_at) : null
  const entryTime = formatTime(position.opened_at)
  const exitTime = position.closed_at ? formatTime(position.closed_at) : null

  // Entry/exit price to display (option price for options, underlying for futures)
  const displayEntryPrice = isOption ? position.entry_option_price : position.entry_price
  const displayCurrentPrice = isOption ? position.current_option_price : position.current_price
  const displayExitPrice = isOption ? position.exit_option_price : position.exit_price

  const handleClose = async () => {
    setClosing(true)
    try {
      await api.closeTrade(position.id)
      onClose?.()
    } catch (error) {
      console.error('Failed to close trade:', error)
    } finally {
      setClosing(false)
    }
  }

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

  const qualificationTags = formatTags(position.tags)

  return (
    <TooltipProvider>
    <Card>
      <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
        <div className="flex flex-col gap-1">
          <CardTitle className="text-sm font-medium flex items-center gap-2">
            <span>{position.ticker}</span>
            {isOption && position.option_type ? (
              <span className={position.option_type.toLowerCase() === 'call' ? 'text-green-500' : 'text-red-500'}>
                {position.option_type.toUpperCase()}
              </span>
            ) : (
              <span className={direction === 'bullish' ? 'text-green-500' : 'text-red-500'}>
                {direction === 'bullish' ? 'LONG' : 'SHORT'}
              </span>
            )}
            <span className="text-muted-foreground font-normal">Qty: 1</span>
          </CardTitle>
          <div className="text-xs text-muted-foreground">
            {isClosed ? `${entryTime} - ${exitTime} • ${duration}` : `${entryTime} • ${formatDuration(position.opened_at)}`}
          </div>
          <div
            className="text-[10px] text-muted-foreground/60 cursor-pointer hover:text-muted-foreground transition-colors"
            onClick={(e) => {
              e.stopPropagation()
              navigator.clipboard.writeText(position.id)
            }}
            title="Click to copy full ID"
          >
            ID: {position.id.substring(0, 8)}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {position.price_source === 'simulated' && (
            <span className="text-xs px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-500 border border-blue-500/20 font-semibold">
              SIM
            </span>
          )}
          {position.is_live && position.schwab_account && (
            <span className={`text-xs px-2 py-0.5 rounded-full border font-semibold ${
              position.schwab_account === 'Demo'
                ? 'bg-yellow-500/10 border-yellow-500/30 text-yellow-600'
                : 'bg-blue-500/10 border-blue-500/30 text-blue-600'
            }`}>
              {position.schwab_account}
            </span>
          )}
          {position.is_live && (
            <span className="text-xs px-2 py-0.5 rounded-full bg-orange-500/10 text-orange-500 border border-orange-500/20 font-semibold">
              LIVE
            </span>
          )}
          {position.breakeven_triggered && (
            <span className="text-xs px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-500 border border-blue-500/20">
              BE
            </span>
          )}
          {/* TIME DECAY warning only for options near expiration */}
          {isOption && !isClosed && minutesToClose >= 0 && minutesToClose <= 30 && (
            <TooltipProvider>
              <Tooltip>
                <TooltipTrigger asChild>
                  <span className="text-xs px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-600 dark:text-amber-400 border border-amber-500/40 font-semibold flex items-center gap-1 cursor-help">
                    <AlertTriangle size={12} />
                    TIME DECAY
                  </span>
                </TooltipTrigger>
                <TooltipContent>
                  <p className="text-xs">
                    {minutesToClose} minute{minutesToClose !== 1 ? 's' : ''} until market close
                    <br />
                    <span className="font-semibold">Options lose value rapidly near expiration</span>
                  </p>
                </TooltipContent>
              </Tooltip>
            </TooltipProvider>
          )}
          <DirectionBadge direction={direction} />
        </div>
      </CardHeader>
      <CardContent>
        <div className="space-y-3">
          <div className="flex items-baseline justify-between">
            <div className="flex flex-col">
              <span className="text-2xl font-bold flex items-baseline gap-2">
                <PnLDisplay value={position.pnl_dollars} type="currency" />
                {!isOption && position.current_price && (
                  <span className={`text-sm ${position.pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                    ({formatPoints(calculatePoints(position.entry_price, position.current_price, direction))})
                  </span>
                )}
              </span>
              {!isClosed && position.price_updated_at && (
                <span className={`text-xs mt-0.5 flex items-center gap-1 ${
                  priceAge >= 90 ? 'text-red-500 font-medium' : 'text-muted-foreground/60'
                }`}>
                  {priceAge >= 90 && <AlertTriangle className="w-3 h-3" />}
                  {formatPriceAge(priceAge)}
                </span>
              )}
            </div>
            <span className="text-sm text-muted-foreground">
              <PnLDisplay value={position.pnl_pct} type="percent" />
            </span>
          </div>

          {/* Peak & Drawdown */}
          <div className="flex items-center justify-between text-xs border-t pt-2">
            <div className="flex items-center gap-1">
              <span className="text-muted-foreground">Peak:</span>
              <span className="font-medium text-green-500">
                {!isOption ? (
                  // Futures: show points
                  `${((position.peak_pnl_pct / 100) * position.entry_price).toFixed(1)} pts`
                ) : (
                  <PnLDisplay value={position.peak_pnl_pct} type="percent" />
                )}
              </span>
            </div>
            <div className="flex items-center gap-1">
              <span className="text-muted-foreground">Drawdown:</span>
              <span className="font-medium text-red-500">
                {!isOption ? (
                  // Futures: show points
                  `${((position.max_drawdown_pct / 100) * position.entry_price).toFixed(1)} pts`
                ) : (
                  <PnLDisplay value={position.max_drawdown_pct} type="percent" />
                )}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 text-sm">
            <div>
              <p className="text-muted-foreground">Confidence</p>
              {position.manual ? (
                <div className="font-medium text-muted-foreground italic">
                  N/A - Manual
                </div>
              ) : (
                <div className="font-medium flex items-center gap-1">
                  <span>{position.raw_confidence ?? 0}%</span>
                  <Tooltip delayDuration={0}>
                    <TooltipTrigger asChild>
                      <span
                        className={`cursor-pointer ${
                          (position.qualified_confidence ?? 0) > (position.raw_confidence ?? 0)
                            ? 'text-green-500'
                            : (position.qualified_confidence ?? 0) < (position.raw_confidence ?? 0)
                            ? 'text-red-500'
                            : 'text-blue-500'
                        }`}
                      >
                        {(position.qualified_confidence ?? 0) > (position.raw_confidence ?? 0)
                          ? '↑'
                          : (position.qualified_confidence ?? 0) < (position.raw_confidence ?? 0)
                          ? '↓'
                          : '•'}
                      </span>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-xs bg-blue-500 text-black border-blue-600">
                      <div className="space-y-2">
                        {/* Confidence Score Change */}
                        <div className="text-xs border-b border-white/20 pb-1">
                          <span className="font-semibold">Raw: {position.raw_confidence ?? 0}% → Qualified: {position.qualified_confidence ?? 0}%</span>
                        </div>

                        {/* Tags */}
                        {typeof qualificationTags === 'string' ? (
                          <p className="text-sm">{qualificationTags}</p>
                        ) : qualificationTags.length > 0 && (
                          <div className="space-y-1">
                            <p className="font-semibold text-xs">Tags:</p>
                            {qualificationTags.map((tag, idx) => (
                              <div key={idx} className="text-xs">
                                <span className="font-medium capitalize">{tag.name}</span>
                                {tag.details && <span className="text-white ml-1">({tag.details})</span>}
                              </div>
                            ))}
                          </div>
                        )}

                        {/* Qualification Details */}
                        {position.qualification_details && (
                          <>
                            {position.qualification_details.nearest_support && (
                              <div className="text-xs">
                                <span className="font-semibold">Support: </span>
                                <span>{position.qualification_details.nearest_support.toFixed(2)}</span>
                              </div>
                            )}
                            {position.qualification_details.nearest_resistance && (
                              <div className="text-xs">
                                <span className="font-semibold">Resistance: </span>
                                <span>{position.qualification_details.nearest_resistance.toFixed(2)}</span>
                              </div>
                            )}
                            {position.qualification_details.confluence_count !== undefined && (
                              <div className="text-xs">
                                <span className="font-semibold">Confluence: </span>
                                <span>{position.qualification_details.confluence_count}</span>
                              </div>
                            )}
                            {position.qualification_details.directional_bias && (
                              <div className="text-xs">
                                <span className="font-semibold">Bias: </span>
                                <span className="capitalize">{position.qualification_details.directional_bias}</span>
                              </div>
                            )}
                            {position.qualification_details.skip_reason && (
                              <div className="text-xs text-red-200">
                                <span className="font-semibold">Skip Reason: </span>
                                <span>{position.qualification_details.skip_reason}</span>
                              </div>
                            )}
                          </>
                        )}
                      </div>
                    </TooltipContent>
                  </Tooltip>
                  <span>{position.qualified_confidence ?? 0}%</span>
                </div>
              )}
            </div>
            {/* Strike - only for options */}
            {isOption && position.strike && (
              <div>
                <p className="text-muted-foreground flex items-center gap-1">
                  Strike
                  {!isClosed && position.current_price && position.option_type && (
                    (position.option_type === 'call' && position.current_price > position.strike) ||
                    (position.option_type === 'put' && position.current_price < position.strike)
                  ) && (
                    <span className="px-1.5 py-0.5 text-xs font-semibold bg-green-500/20 text-green-600 dark:text-green-400 border border-green-500/30 rounded">
                      ITM
                    </span>
                  )}
                </p>
                <p className="font-medium">${formatPrice(position.strike)}</p>
              </div>
            )}
            <div>
              <div className="text-muted-foreground flex items-center">
                Entry
                {isOption && (
                  <PriceSourceTooltip
                    source={position.entry_quote_source}
                    price={displayEntryPrice ?? 0}
                    label="Entry"
                  />
                )}
              </div>
              <p className={`font-medium ${
                isOption && position.entry_quote_source?.price_source === 'calculated' ? 'text-amber-500' : ''
              }`}>
                ${formatPrice(displayEntryPrice ?? 0)}
              </p>
            </div>
            <div>
              <div className="text-muted-foreground flex items-center">
                {isClosed ? 'Exit' : 'Current'}
                {isOption && (
                  <PriceSourceTooltip
                    source={isClosed ? position.exit_quote_source : position.current_quote_source}
                    price={isClosed ? (displayExitPrice ?? 0) : (displayCurrentPrice ?? 0)}
                    label={isClosed ? 'Exit' : 'Current'}
                  />
                )}
              </div>
              <p className={`font-medium ${
                isOption && (isClosed ? position.exit_quote_source : position.current_quote_source)?.price_source === 'calculated'
                  ? 'text-amber-500'
                  : ''
              }`}>
                ${formatPrice(isClosed ? (displayExitPrice ?? 0) : (displayCurrentPrice ?? 0))}
              </p>
            </div>
            <div>
              <p className="text-muted-foreground">Target</p>
              {!isClosed ? (
                <div className="flex flex-col gap-0.5">
                  <div className="flex items-center gap-2">
                    <span className="font-medium text-green-500">
                      {position.spx_profit_target
                        ? `SPX $${position.spx_profit_target.toFixed(2)}`
                        : position.profit_target && displayEntryPrice
                        ? `$${(displayEntryPrice * (1 + position.profit_target / 100)).toFixed(2)}`
                        : 'None'}
                    </span>
                    <button
                      onClick={() => {
                        setSPXEditorMode('target')
                        setShowSPXEditor(true)
                      }}
                      className="px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap"
                      title="Set profit target"
                    >
                      Edit
                    </button>
                  </div>
                  {position.spx_profit_target && position.current_price && (
                    <span className="text-xs text-muted-foreground">
                      {Math.abs(position.spx_profit_target - position.current_price).toFixed(1)} pts away
                    </span>
                  )}
                </div>
              ) : (
                <p className="font-medium text-green-500">
                  {position.spx_profit_target
                    ? `SPX $${position.spx_profit_target.toFixed(2)}`
                    : position.profit_target && displayEntryPrice
                    ? `$${(displayEntryPrice * (1 + position.profit_target / 100)).toFixed(2)}`
                    : 'None'}
                </p>
              )}
            </div>
            <div>
              <p className="text-muted-foreground">Stop</p>
              {!isClosed ? (
                <div className="flex flex-col gap-0.5">
                  <div className="flex items-center gap-2">
                    <span className={`font-medium ${position.breakeven_triggered ? 'text-blue-500' : 'text-red-500'}`}>
                      {position.stop_loss_option_price
                        ? `$${position.stop_loss_option_price.toFixed(2)}`
                        : position.spx_stop_loss
                        ? `SPX $${position.spx_stop_loss.toFixed(2)}`
                        : position.breakeven_triggered
                        ? 'BE'
                        : position.stop_loss && displayEntryPrice
                        ? `$${(displayEntryPrice * (1 - position.stop_loss / 100)).toFixed(2)}`
                        : 'None'}
                    </span>
                    <button
                      onClick={() => {
                        setSPXEditorMode('stop')
                        setShowSPXEditor(true)
                      }}
                      className="px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap"
                      title="Set stop loss"
                    >
                      Edit
                    </button>
                  </div>
                  {position.spx_stop_loss && position.current_price && !position.breakeven_triggered && (
                    <span className="text-xs text-muted-foreground">
                      {Math.abs(position.spx_stop_loss - position.current_price).toFixed(1)} pts away
                    </span>
                  )}
                </div>
              ) : (
                <p className={`font-medium ${position.breakeven_triggered ? 'text-blue-500' : 'text-red-500'}`}>
                  {position.stop_loss_option_price
                    ? `$${position.stop_loss_option_price.toFixed(2)}`
                    : position.spx_stop_loss
                    ? `SPX $${position.spx_stop_loss.toFixed(2)}`
                    : position.breakeven_triggered
                    ? 'BE'
                    : position.stop_loss && displayEntryPrice
                    ? `$${(displayEntryPrice * (1 - position.stop_loss / 100)).toFixed(2)}`
                    : 'None'}
                </p>
              )}
            </div>
          </div>

          {/* Greeks Section - only for options */}
          {isOption && (
            <div className="border-t pt-3 space-y-2">
              <div className="grid grid-cols-3 gap-3 text-sm">
                <div>
                  <p className="text-muted-foreground text-xs">Delta</p>
                  <p className="font-medium">
                    {!isClosed && position.current_delta ? (
                      <span className="flex items-center gap-1">
                        {position.current_delta.toFixed(3)}
                        {position.entry_delta && position.current_delta && (() => {
                          const changePct = ((position.current_delta - position.entry_delta) / position.entry_delta) * 100
                          return changePct !== 0 ? (
                            <span className={`text-xs ${changePct > 0 ? 'text-green-500' : 'text-red-500'}`}>
                              {changePct > 0 ? '+' : ''}{changePct.toFixed(1)}%
                            </span>
                          ) : null
                        })()}
                      </span>
                    ) : isClosed && position.entry_delta ? (
                      <span className="flex items-center gap-1">
                        {position.entry_delta.toFixed(3)}
                        {position.entry_delta && position.option_type && (() => {
                          const finalDelta = position.option_type === 'call' ? 1.0 : -1.0
                          const changePct = ((finalDelta - position.entry_delta) / Math.abs(position.entry_delta)) * 100
                          return (
                            <span className={`text-xs ${changePct > 0 ? 'text-green-500' : 'text-red-500'}`}>
                              {changePct > 0 ? '+' : ''}{changePct.toFixed(1)}%
                            </span>
                          )
                        })()}
                      </span>
                    ) : position.entry_delta ? (
                      position.entry_delta.toFixed(3)
                    ) : (
                      'N/A'
                    )}
                  </p>
                </div>
                <div>
                  <p className="text-muted-foreground text-xs">IV</p>
                  <p className="font-medium">
                    {!isClosed && position.current_iv ? (
                      <span className="flex items-center gap-1">
                        {position.current_iv.toFixed(1)}%
                        {position.entry_iv && position.current_iv && (() => {
                          const changePct = ((position.current_iv - position.entry_iv) / position.entry_iv) * 100
                          return changePct !== 0 ? (
                            <span className={`text-xs ${changePct > 0 ? 'text-green-500' : 'text-red-500'}`}>
                              {changePct > 0 ? '+' : ''}{changePct.toFixed(1)}%
                            </span>
                          ) : null
                        })()}
                      </span>
                    ) : isClosed && position.exit_iv && position.entry_iv ? (
                      <span className="flex items-center gap-1">
                        {position.exit_iv.toFixed(1)}%
                        {(() => {
                          const changePct = ((position.exit_iv - position.entry_iv) / position.entry_iv) * 100
                          return (
                            <span className={`text-xs ${changePct > 0 ? 'text-green-500' : 'text-red-500'}`}>
                              {changePct > 0 ? '+' : ''}{changePct.toFixed(1)}%
                            </span>
                          )
                        })()}
                      </span>
                    ) : isClosed && position.exit_iv ? (
                      <span>{position.exit_iv.toFixed(1)}%</span>
                    ) : position.entry_iv ? (
                      `${position.entry_iv.toFixed(1)}%`
                    ) : (
                      'N/A'
                    )}
                  </p>
                </div>
                <div>
                  <p className="text-muted-foreground text-xs">Gamma</p>
                  <p className="font-medium">
                    {!isClosed && position.current_gamma ? (
                      <span className="flex items-center gap-1">
                        {position.current_gamma.toFixed(4)}
                        {position.entry_gamma && position.current_gamma && (() => {
                          const changePct = ((position.current_gamma - position.entry_gamma) / position.entry_gamma) * 100
                          return changePct !== 0 ? (
                            <span className={`text-xs ${changePct > 0 ? 'text-green-500' : 'text-red-500'}`}>
                              {changePct > 0 ? '+' : ''}{changePct.toFixed(1)}%
                            </span>
                          ) : null
                        })()}
                      </span>
                    ) : isClosed && position.exit_gamma && position.entry_gamma ? (
                      <span className="flex items-center gap-1">
                        {position.exit_gamma.toFixed(4)}
                        {(() => {
                          const changePct = ((position.exit_gamma - position.entry_gamma) / position.entry_gamma) * 100
                          return (
                            <span className={`text-xs ${changePct > 0 ? 'text-green-500' : 'text-red-500'}`}>
                              {changePct > 0 ? '+' : ''}{changePct.toFixed(1)}%
                            </span>
                          )
                        })()}
                      </span>
                    ) : isClosed && position.exit_gamma ? (
                      position.exit_gamma.toFixed(4)
                    ) : position.entry_gamma ? (
                      position.entry_gamma.toFixed(4)
                    ) : (
                      'N/A'
                    )}
                  </p>
                </div>
              </div>
            </div>
          )}

          {isClosed ? (
            <div className="text-sm">
              <p className="text-muted-foreground">Exit Reason</p>
              <p className="font-medium">{formatExitReason(position.exit_reason || '')}</p>
            </div>
          ) : (
            <>
              <Button
                variant="destructive"
                size="sm"
                className="w-full"
                onClick={() => setShowCloseConfirm(true)}
              >
                Close Position
              </Button>

              <ConfirmDialog
                open={showCloseConfirm}
                onOpenChange={setShowCloseConfirm}
                title="Close Position"
                description={`Are you sure you want to close this ${position.ticker} ${isOption && position.option_type ? position.option_type.toUpperCase() : (direction === 'bullish' ? 'LONG' : 'SHORT')} position? Current P&L: ${position.pnl_pct > 0 ? '+' : ''}${position.pnl_pct.toFixed(1)}%`}
                confirmText="Close Position"
                cancelText="Keep Open"
                variant="destructive"
                onConfirm={handleClose}
                loading={closing}
              />

              <SPXTargetStopEditor
                isOpen={showSPXEditor}
                onClose={() => setShowSPXEditor(false)}
                tradeId={position.id}
                currentPrice={position.current_price || position.entry_price}
                optionType={isOption && position.option_type ? position.option_type : (direction === 'bullish' ? 'call' : 'put')}
                currentTarget={position.spx_profit_target}
                currentStop={position.spx_stop_loss}
                initialMode={spxEditorMode}
                onUpdate={() => onClose?.()}
                entryOptionPrice={displayEntryPrice ?? 0}
                isOption={isOption}
              />
            </>
          )}
        </div>
      </CardContent>
    </Card>
    </TooltipProvider>
  )
}
