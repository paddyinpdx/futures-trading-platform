import { useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { PnLDisplay } from './PnLDisplay'
import { DirectionBadge } from './DirectionBadge'
import { PriceTargetEditor } from './PriceTargetEditor'
import { TradeLogsDialog } from './TradeLogsDialog'
import { PriceAge } from '@/components/common/PriceAge'
import { formatPrice } from '@/lib/utils'
import type { Position } from '@/api/types'
import { api } from '@/api/client'
import { FileText } from 'lucide-react'

// Calculate points change for futures (whole dollar change)
function calculatePoints(entryPrice: number, currentPrice: number, direction: string): number {
  const points = currentPrice - entryPrice
  // For SHORT positions, invert the sign (gain when price drops)
  // Backend may store 'short' or 'bearish' depending on the code path
  const isShort = direction === 'short' || direction === 'bearish'
  return isShort ? -points : points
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
  const seconds = Math.floor((diffMs % (1000 * 60)) / 1000)

  if (hours > 0) {
    return `${hours}h ${minutes}m`
  }
  if (minutes > 0) {
    return `${minutes}m`
  }
  // For very short trades, show seconds or "< 1m"
  if (seconds > 0) {
    return `${seconds}s`
  }
  return '< 1s'
}

function formatTime(timestamp: string): string {
  const date = new Date(timestamp)
  return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true })
}

function formatExitReason(reason: string): string {
  if (!reason) return 'Manual'
  // Handle special cases first
  if (reason.toLowerCase() === 'lost_ema') return 'Lost 5m 8 EMA'

  const acronyms = ['EOD', 'EMA', 'BE', 'PT', 'SL']
  return reason
    .split('_')
    .map(word => {
      const upper = word.toUpperCase()
      if (acronyms.includes(upper)) return upper
      return word.charAt(0).toUpperCase() + word.slice(1).toLowerCase()
    })
    .join(' ')
}

export function PositionCard({ position, onClose, isClosed = false }: PositionCardProps) {
  const [showCloseConfirm, setShowCloseConfirm] = useState(false)
  const [closing, setClosing] = useState(false)
  const [showPriceEditor, setShowPriceEditor] = useState(false)
  const [priceEditorMode, setPriceEditorMode] = useState<'target' | 'stop'>('target')
  const [showLogs, setShowLogs] = useState(false)

  const direction = position.direction
  const duration = isClosed ? formatDuration(position.opened_at, position.closed_at) : null
  const entryTime = formatTime(position.opened_at)
  const exitTime = position.closed_at ? formatTime(position.closed_at) : null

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


  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
        <div className="flex flex-col gap-1">
          <CardTitle className="text-sm font-medium flex items-center gap-2">
            <span>{position.ticker}</span>
            <span className="text-muted-foreground">×{position.quantity}</span>
            <span className={direction === 'long' ? 'text-green-500' : 'text-red-500'}>
              {direction === 'long' ? 'LONG' : 'SHORT'}
            </span>
          </CardTitle>
          <div className="text-xs text-muted-foreground">
            {isClosed ? `${entryTime} - ${exitTime} • ${duration}` : `${entryTime} • ${formatDuration(position.opened_at)}`}
          </div>
          <div className="flex items-center gap-2">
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
            <button
              onClick={(e) => {
                e.stopPropagation()
                setShowLogs(true)
              }}
              className="text-muted-foreground/60 hover:text-muted-foreground transition-colors"
              title="View trade logs"
            >
              <FileText className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {position.price_source === 'simulated' && (
            <span className="text-xs px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-500 border border-blue-500/20 font-semibold">
              SIM
            </span>
          )}
          {position.is_live && position.trading_account && (
            <span className="text-xs px-2 py-0.5 rounded-full border font-semibold bg-blue-500/10 border-blue-500/30 text-blue-600">
              {position.trading_account}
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
          <DirectionBadge direction={direction} />
        </div>
      </CardHeader>
      <CardContent>
        <div className="space-y-3">
          <div className="flex items-baseline justify-between">
            <div className="flex flex-col">
              <span className="text-2xl font-bold">
                <PnLDisplay value={position.pnl_dollars} type="currency" />
              </span>
              {!isClosed && (
                <PriceAge timestamp={position.price_updated_at} staleThreshold={90} className="mt-0.5" />
              )}
            </div>
            <span className="text-sm text-muted-foreground">
              {/* Show points change for futures */}
              <span className={position.pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}>
                {formatPoints(calculatePoints(
                  position.entry_price,
                  isClosed ? (position.exit_price ?? position.entry_price) : (position.current_price ?? position.entry_price),
                  direction
                ))}
              </span>
            </span>
          </div>

          {/* Peak & Drawdown */}
          <div className="flex items-center justify-between text-xs border-t pt-2">
            <div className="flex items-center gap-1">
              <span className="text-muted-foreground">Peak:</span>
              <span className="font-medium text-green-500">
                {/* Show points */}
                {`${((position.peak_pnl_pct / 100) * position.entry_price).toFixed(1)} pts`}
              </span>
            </div>
            <div className="flex items-center gap-1">
              <span className="text-muted-foreground">Drawdown:</span>
              <span className="font-medium text-red-500">
                {/* Show points */}
                {`${((position.max_drawdown_pct / 100) * position.entry_price).toFixed(1)} pts`}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 text-sm">
            {/* Row 1: Trade Alert */}
            <div>
              <p className="text-muted-foreground">Trade Alert</p>
              {position.manual ? (
                <div className="font-medium text-muted-foreground italic">
                  Manual
                </div>
              ) : (
                <div className="font-medium">
                  {position.alert_source ?? 'N/A'}: {position.raw_confidence ?? 0}
                  <span className={
                    (position.qualified_confidence ?? 0) > (position.raw_confidence ?? 0)
                      ? 'text-green-500'
                      : (position.qualified_confidence ?? 0) < (position.raw_confidence ?? 0)
                      ? 'text-red-500'
                      : 'text-muted-foreground'
                  }> → </span>
                  {position.qualified_confidence ?? 0}
                </div>
              )}
            </div>
            <div></div>

            {/* Row 2: Entry and Exit */}
            <div>
              <div className="text-muted-foreground">Entry</div>
              <p className="font-medium">${formatPrice(position.entry_price)}</p>
            </div>
            <div>
              <div className="text-muted-foreground">Exit</div>
              <p className="font-medium">
                {isClosed ? (
                  <span className="flex items-center gap-1">
                    ${formatPrice(position.exit_price ?? 0)}
                    <span className={`text-xs ${
                      calculatePoints(position.entry_price, position.exit_price ?? position.entry_price, direction) >= 0
                        ? 'text-green-500'
                        : 'text-red-500'
                    }`}>
                      ({formatPoints(calculatePoints(position.entry_price, position.exit_price ?? position.entry_price, direction))})
                    </span>
                  </span>
                ) : (
                  <span className="text-muted-foreground italic">TBD</span>
                )}
              </p>
            </div>

            {/* Row 3: Target and Stop */}
            <div>
              <p className="text-muted-foreground">Target</p>
              {!isClosed ? (
                <div className="flex flex-col gap-0.5">
                  <div className="flex items-center gap-2">
                    <span className="font-medium text-green-500">
                      {position.price_profit_target
                        ? `$${position.price_profit_target.toFixed(2)}`
                        : position.profit_target
                        ? `${position.profit_target}%`
                        : 'None'}
                    </span>
                    <button
                      onClick={() => {
                        setPriceEditorMode('target')
                        setShowPriceEditor(true)
                      }}
                      className="px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap"
                      title="Set profit target"
                    >
                      Edit
                    </button>
                  </div>
                  {position.price_profit_target && position.current_price && (
                    <span className="text-xs text-muted-foreground">
                      {Math.abs(position.price_profit_target - position.current_price).toFixed(1)} pts away
                    </span>
                  )}
                </div>
              ) : (
                <p className="font-medium text-green-500">
                  {position.price_profit_target
                    ? <>
                        ${position.price_profit_target.toFixed(2)}
                        <span className={`text-xs ml-1 ${
                          calculatePoints(position.entry_price, position.price_profit_target, position.direction) >= 0
                            ? 'text-green-500'
                            : 'text-red-500'
                        }`}>
                          ({formatPoints(calculatePoints(position.entry_price, position.price_profit_target, position.direction))})
                        </span>
                      </>
                    : position.profit_target
                    ? `${position.profit_target}%`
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
                      {position.price_stop_loss
                        ? `$${position.price_stop_loss.toFixed(2)}`
                        : position.breakeven_triggered
                        ? 'BE'
                        : position.stop_loss
                        ? `${position.stop_loss}%`
                        : 'None'}
                    </span>
                    <button
                      onClick={() => {
                        setPriceEditorMode('stop')
                        setShowPriceEditor(true)
                      }}
                      className="px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap"
                      title="Set stop loss"
                    >
                      Edit
                    </button>
                  </div>
                  {position.price_stop_loss && position.current_price && !position.breakeven_triggered && (
                    <span className="text-xs text-muted-foreground">
                      {Math.abs(position.price_stop_loss - position.current_price).toFixed(1)} pts away
                    </span>
                  )}
                </div>
              ) : (
                <p className={`font-medium ${position.breakeven_triggered ? 'text-blue-500' : 'text-red-500'}`}>
                  {position.price_stop_loss
                    ? <>
                        ${position.price_stop_loss.toFixed(2)}
                        <span className={`text-xs ml-1 ${
                          calculatePoints(position.entry_price, position.price_stop_loss, position.direction) >= 0
                            ? 'text-green-500'
                            : 'text-red-500'
                        }`}>
                          ({formatPoints(calculatePoints(position.entry_price, position.price_stop_loss, position.direction))})
                        </span>
                      </>
                    : position.breakeven_triggered
                    ? 'BE'
                    : position.stop_loss
                    ? `${position.stop_loss}%`
                    : 'None'}
                </p>
              )}
            </div>
          </div>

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
                description={`Are you sure you want to close this ${position.ticker} ${direction === 'long' ? 'LONG' : 'SHORT'} position? Current P&L: ${position.pnl_pct > 0 ? '+' : ''}${position.pnl_pct.toFixed(1)}%`}
                confirmText="Close Position"
                cancelText="Keep Open"
                variant="destructive"
                onConfirm={handleClose}
                loading={closing}
              />

              <PriceTargetEditor
                isOpen={showPriceEditor}
                onClose={() => setShowPriceEditor(false)}
                tradeId={position.id}
                currentPrice={position.current_price || position.entry_price}
                direction={direction}
                currentTarget={position.price_profit_target}
                currentStop={position.price_stop_loss}
                initialMode={priceEditorMode}
                onUpdate={() => onClose?.()}
              />
            </>
          )}
        </div>
      </CardContent>

      <TradeLogsDialog
        isOpen={showLogs}
        onClose={() => setShowLogs(false)}
        tradeId={position.id}
        ticker={position.ticker}
      />
    </Card>
  )
}
