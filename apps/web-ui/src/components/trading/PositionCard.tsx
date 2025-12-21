import { useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { PnLDisplay } from './PnLDisplay'
import { DirectionBadge } from './DirectionBadge'
import { formatPrice } from '@/lib/utils'
import type { Position } from '@/api/types'
import { api } from '@/api/client'

interface PositionCardProps {
  position: Position
  onClose?: () => void
  isClosed?: boolean
}

const MODES = ['runner', 'scalper', 'trailing', 'aggressive']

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

function calculateProgressPct(
  currentPrice: number,
  stopPrice: number,
  targetPrice: number,
  optionType: string
): number {
  // Calculate where current price is between stop and target
  // For calls: target > entry > stop
  // For puts: stop > entry > target

  if (optionType === 'call') {
    // Call: price rises toward target
    const range = targetPrice - stopPrice
    const progress = currentPrice - stopPrice
    return Math.max(0, Math.min(100, (progress / range) * 100))
  } else {
    // Put: price falls toward target
    const range = stopPrice - targetPrice
    const progress = stopPrice - currentPrice
    return Math.max(0, Math.min(100, (progress / range) * 100))
  }
}

export function PositionCard({ position, onClose, isClosed = false }: PositionCardProps) {
  const [changing, setChanging] = useState(false)
  const [adjustingStop, setAdjustingStop] = useState(false)
  const [pendingStopLoss, setPendingStopLoss] = useState<number | null>(null)
  const [adjustingTarget, setAdjustingTarget] = useState(false)
  const [pendingTarget, setPendingTarget] = useState<number | null | undefined>(undefined)
  const [showCloseConfirm, setShowCloseConfirm] = useState(false)
  const [closing, setClosing] = useState(false)

  // Direction should match option type: call = bullish, put = bearish
  const direction = position.option_type.toLowerCase() === 'call' ? 'bullish' : 'bearish'
  const duration = formatDuration(position.opened_at, position.closed_at)
  const entryTime = formatTime(position.opened_at)

  // Current stop loss value (either pending or saved)
  // When breakeven is triggered, treat it as 0% not the stored value
  const baseStopLoss = position.breakeven_triggered ? 0 : (position.stop_loss || 0)
  const currentStopLoss = pendingStopLoss !== null ? pendingStopLoss : baseStopLoss
  const hasStopChanges = pendingStopLoss !== null && pendingStopLoss !== baseStopLoss

  // Current profit target value (either pending or saved)
  const baseTarget = position.profit_target || null
  const currentTarget = pendingTarget !== undefined ? pendingTarget : baseTarget
  const hasTargetChanges = pendingTarget !== undefined && pendingTarget !== baseTarget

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

  const handleModeChange = async (event: React.ChangeEvent<HTMLSelectElement>) => {
    const newMode = event.target.value
    if (newMode === position.management_mode) return

    setChanging(true)
    try {
      await api.updateTradeMode(position.id, newMode)
      onClose?.() // Trigger refresh
    } catch (error) {
      console.error('Failed to change mode:', error)
    } finally {
      setChanging(false)
    }
  }

  const adjustStopLoss = (delta: number) => {
    // When breakeven is triggered, treat current stop as 0%, not the stored stop_loss value
    const baseStop = position.breakeven_triggered ? 0 : (position.stop_loss || 0)
    const current = pendingStopLoss !== null ? pendingStopLoss : baseStop
    const newStop = Math.max(5, Math.min(100, current + delta))
    if (newStop !== current) {
      setPendingStopLoss(newStop)
    }
  }

  const commitStopLoss = async () => {
    if (pendingStopLoss === null) return

    setAdjustingStop(true)
    try {
      const previousStop = baseStopLoss
      const action = pendingStopLoss < previousStop ? 'raised' : 'lowered'
      await api.updateStopLoss(position.id, pendingStopLoss, action)
      setPendingStopLoss(null)
      onClose?.() // Trigger refresh
    } catch (error) {
      console.error('Failed to update stop loss:', error)
    } finally {
      setAdjustingStop(false)
    }
  }

  const cancelStopLossChange = () => {
    setPendingStopLoss(null)
  }

  const adjustTarget = (delta: number) => {
    const current = currentTarget || 0

    if (current === 0 && delta > 0) {
      // First up click from None: set to 50%
      setPendingTarget(50)
      return
    }

    const newTarget = current + delta

    // If decreasing below 10%, set to None (null)
    if (newTarget < 10) {
      setPendingTarget(null)
      return
    }

    // Cap at 500%
    const cappedTarget = Math.min(500, newTarget)
    if (cappedTarget !== current) {
      setPendingTarget(cappedTarget)
    }
  }

  const commitTarget = async () => {
    if (pendingTarget === undefined) return

    setAdjustingTarget(true)
    try {
      await api.updateProfitTarget(position.id, pendingTarget)
      setPendingTarget(undefined)
      onClose?.() // Trigger refresh
    } catch (error) {
      console.error('Failed to update profit target:', error)
    } finally {
      setAdjustingTarget(false)
    }
  }

  const cancelTargetChange = () => {
    setPendingTarget(undefined)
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
          <CardTitle className="text-sm font-medium">
            {position.ticker} {position.option_type.toUpperCase()}
          </CardTitle>
          <div className="text-xs text-muted-foreground">
            {entryTime} • {duration}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {position.price_source === 'simulated' ? (
            <span className="text-xs px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-500 border border-blue-500/20 font-semibold">
              SIM
            </span>
          ) : (
            <span className="text-xs px-2 py-0.5 rounded-full bg-green-500/10 text-green-500 border border-green-500/20 font-semibold">
              LIVE
            </span>
          )}
          <span className={`text-xs px-2 py-0.5 rounded-full border font-semibold ${
            position.schwab_account === 'Demo'
              ? 'bg-yellow-500/10 border-yellow-500/30 text-yellow-600'
              : 'bg-blue-500/10 border-blue-500/30 text-blue-600'
          }`}>
            {position.schwab_account}
          </span>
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
            <span className="text-2xl font-bold">
              <PnLDisplay value={position.pnl_pct} type="percent" />
            </span>
            <span className="text-sm text-muted-foreground">
              <PnLDisplay value={position.pnl_dollars} type="currency" />
            </span>
          </div>

          {/* Peak & Drawdown */}
          <div className="flex items-center justify-between text-xs border-t pt-2">
            <div className="flex items-center gap-1">
              <span className="text-muted-foreground">Peak:</span>
              <span className="font-medium text-green-500">
                <PnLDisplay value={position.peak_pnl_pct} type="percent" />
              </span>
            </div>
            <div className="flex items-center gap-1">
              <span className="text-muted-foreground">Drawdown:</span>
              <span className="font-medium text-red-500">
                <PnLDisplay value={position.max_drawdown_pct} type="percent" />
              </span>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 text-sm">
            <div>
              <p className="text-muted-foreground">Strike</p>
              <p className="font-medium">${formatPrice(position.strike)}</p>
            </div>
            <div>
              <p className="text-muted-foreground">Entry</p>
              <p className="font-medium">${formatPrice(position.entry_option_price)}</p>
            </div>
            <div>
              <p className="text-muted-foreground">{isClosed ? 'Exit' : 'Current'}</p>
              <p className="font-medium">
                ${formatPrice(isClosed ? (position.exit_option_price ?? 0) : (position.current_option_price ?? 0))}
              </p>
            </div>
            <div>
              <p className="text-muted-foreground">Confidence</p>
              <div className="font-medium flex items-center gap-1">
                <span>{position.original_confidence}%</span>
                <Tooltip delayDuration={0}>
                  <TooltipTrigger asChild>
                    <span
                      className={`cursor-pointer ${
                        position.confidence > position.original_confidence
                          ? 'text-green-500'
                          : position.confidence < position.original_confidence
                          ? 'text-red-500'
                          : 'text-blue-500'
                      }`}
                    >
                      {position.confidence > position.original_confidence
                        ? '↑'
                        : position.confidence < position.original_confidence
                        ? '↓'
                        : '•'}
                    </span>
                  </TooltipTrigger>
                  <TooltipContent className="max-w-xs bg-blue-500 text-black border-blue-600">
                    {typeof qualificationTags === 'string' ? (
                      <p className="text-sm">{qualificationTags}</p>
                    ) : (
                      <div className="space-y-1">
                        <p className="font-semibold text-xs mb-2">Qualification Tags:</p>
                        {qualificationTags.map((tag, idx) => (
                          <div key={idx} className="text-xs">
                            <span className="font-medium capitalize">{tag.name}</span>
                            {tag.details && <span className="text-white ml-1">({tag.details})</span>}
                          </div>
                        ))}
                      </div>
                    )}
                  </TooltipContent>
                </Tooltip>
                <span>{position.confidence}%</span>
              </div>
            </div>
            <div>
              <p className="text-muted-foreground">Target</p>
              {!isClosed ? (
                <div className="flex items-center gap-1">
                  <button
                    onClick={() => adjustTarget(-10)}
                    disabled={adjustingTarget || (currentTarget !== null && currentTarget <= 10)}
                    className="h-5 w-5 rounded text-xs hover:bg-muted disabled:opacity-30 disabled:cursor-not-allowed"
                    title="Lower target (easier to hit)"
                  >
                    ↓
                  </button>
                  <span className={`font-medium ${
                    hasTargetChanges ? 'text-yellow-500' : 'text-green-500'
                  }`}>
                    {currentTarget ? `+${currentTarget}%` : 'None'}
                  </span>
                  <button
                    onClick={() => adjustTarget(10)}
                    disabled={adjustingTarget || (currentTarget !== null && currentTarget >= 500)}
                    className="h-5 w-5 rounded text-xs hover:bg-muted disabled:opacity-30 disabled:cursor-not-allowed"
                    title="Raise target (higher profit)"
                  >
                    ↑
                  </button>
                  {hasTargetChanges && (
                    <>
                      <button
                        onClick={commitTarget}
                        disabled={adjustingTarget}
                        className="h-5 w-5 rounded text-xs bg-green-500/20 text-green-500 hover:bg-green-500/30 disabled:opacity-50"
                        title="Commit change"
                      >
                        ✓
                      </button>
                      <button
                        onClick={cancelTargetChange}
                        disabled={adjustingTarget}
                        className="h-5 w-5 rounded text-xs bg-red-500/20 text-red-500 hover:bg-red-500/30 disabled:opacity-50"
                        title="Cancel change"
                      >
                        ✕
                      </button>
                    </>
                  )}
                </div>
              ) : (
                <p className="font-medium text-green-500">
                  {position.profit_target ? `+${position.profit_target}%` : 'None'}
                </p>
              )}
            </div>
            <div>
              <p className="text-muted-foreground">Stop</p>
              {!isClosed ? (
                <div className="flex items-center gap-1">
                  <button
                    onClick={() => adjustStopLoss(-5)}
                    disabled={adjustingStop || currentStopLoss <= 5 || (position.breakeven_triggered && !hasChanges)}
                    className="h-5 w-5 rounded text-xs hover:bg-muted disabled:opacity-30 disabled:cursor-not-allowed"
                    title="Raise stop (tighter, less loss)"
                  >
                    ↑
                  </button>
                  <span className={`font-medium ${
                    hasChanges ? 'text-yellow-500' :
                    position.breakeven_triggered ? 'text-blue-500' :
                    'text-red-500'
                  }`}>
                    {hasChanges ? `-${currentStopLoss}%` :
                     position.breakeven_triggered ? 'BE (0%)' :
                     currentStopLoss ? `-${currentStopLoss}%` : 'None'}
                  </span>
                  <button
                    onClick={() => adjustStopLoss(5)}
                    disabled={adjustingStop || currentStopLoss >= 100}
                    className="h-5 w-5 rounded text-xs hover:bg-muted disabled:opacity-30 disabled:cursor-not-allowed"
                    title="Lower stop (wider, more loss)"
                  >
                    ↓
                  </button>
                  {hasChanges && (
                    <>
                      <button
                        onClick={commitStopLoss}
                        disabled={adjustingStop}
                        className="h-5 w-5 rounded text-xs bg-green-500/20 text-green-500 hover:bg-green-500/30 disabled:opacity-50"
                        title="Commit change"
                      >
                        ✓
                      </button>
                      <button
                        onClick={cancelStopLossChange}
                        disabled={adjustingStop}
                        className="h-5 w-5 rounded text-xs bg-red-500/20 text-red-500 hover:bg-red-500/30 disabled:opacity-50"
                        title="Cancel change"
                      >
                        ✕
                      </button>
                    </>
                  )}
                </div>
              ) : (
                <p className={`font-medium ${position.breakeven_triggered ? 'text-blue-500' : 'text-red-500'}`}>
                  {position.breakeven_triggered ? 'BE (0%)' :
                   position.stop_loss ? `-${position.stop_loss}%` : 'None'}
                </p>
              )}
            </div>
          </div>

          {/* Greeks Section */}
          <div className="border-t pt-3 space-y-2">
            <div className="text-xs font-semibold text-muted-foreground">Option Greeks</div>
            <div className="grid grid-cols-3 gap-3 text-sm">
              <div>
                <p className="text-muted-foreground text-xs">Delta</p>
                <p className="font-medium font-mono">
                  {position.entry_delta ? position.entry_delta.toFixed(3) : 'N/A'}
                </p>
              </div>
              <div>
                <p className="text-muted-foreground text-xs">IV {isClosed && position.exit_iv ? '(Entry)' : ''}</p>
                <p className="font-medium font-mono">
                  {position.entry_iv ? `${(position.entry_iv * 100).toFixed(1)}%` : 'N/A'}
                </p>
              </div>
              <div>
                <p className="text-muted-foreground text-xs">Gamma {isClosed && position.exit_gamma ? '(Entry)' : ''}</p>
                <p className="font-medium font-mono">
                  {position.entry_gamma ? position.entry_gamma.toFixed(4) : 'N/A'}
                </p>
              </div>
            </div>
            {isClosed && (position.exit_iv || position.exit_gamma) && (
              <div className="grid grid-cols-3 gap-3 text-sm pt-1">
                <div></div>
                <div>
                  <p className="text-muted-foreground text-xs">IV (Exit)</p>
                  <p className="font-medium font-mono">
                    {position.exit_iv ? `${(position.exit_iv * 100).toFixed(1)}%` : 'N/A'}
                  </p>
                </div>
                <div>
                  <p className="text-muted-foreground text-xs">Gamma (Exit)</p>
                  <p className="font-medium font-mono">
                    {position.exit_gamma ? position.exit_gamma.toFixed(4) : 'N/A'}
                  </p>
                </div>
              </div>
            )}
          </div>

          {/* SPX Price Targets Section (for spx_price mode) */}
          {position.target_mode === 'spx_price' && !isClosed && position.current_price && (
            <div className="border-t pt-3 space-y-2">
              <div className="text-xs font-semibold text-muted-foreground">SPX Price Targets</div>

              {/* Current SPX */}
              <div className="flex justify-between text-sm">
                <span className="text-muted-foreground">Current SPX</span>
                <span className="font-mono font-medium">${position.current_price.toFixed(2)}</span>
              </div>

              {/* Profit Target */}
              {position.spx_profit_target && (
                <div className="flex justify-between text-sm">
                  <span className="text-muted-foreground">Target</span>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-green-500">
                      ${position.spx_profit_target.toFixed(2)}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      ({position.option_type === 'call' ? '↑' : '↓'}
                      {Math.abs(position.spx_profit_target - position.current_price).toFixed(1)} pts)
                    </span>
                  </div>
                </div>
              )}

              {/* Stop Loss */}
              {position.spx_stop_loss && (
                <div className="flex justify-between text-sm">
                  <span className="text-muted-foreground">Stop</span>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-red-500">
                      ${position.spx_stop_loss.toFixed(2)}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      ({position.option_type === 'call' ? '↓' : '↑'}
                      {Math.abs(position.spx_stop_loss - position.current_price).toFixed(1)} pts)
                    </span>
                  </div>
                </div>
              )}

              {/* Progress Bar (Stop → Entry → Target) */}
              {position.spx_stop_loss && position.spx_profit_target && (
                <div className="mt-2">
                  <div className="h-2 bg-muted rounded-full overflow-hidden">
                    <div
                      className="h-full bg-gradient-to-r from-red-500 via-yellow-500 to-green-500"
                      style={{
                        width: `${calculateProgressPct(
                          position.current_price,
                          position.spx_stop_loss,
                          position.spx_profit_target,
                          position.option_type
                        )}%`
                      }}
                    />
                  </div>
                  <div className="flex justify-between text-xs text-muted-foreground mt-1">
                    <span>Stop</span>
                    <span>Entry</span>
                    <span>Target</span>
                  </div>
                </div>
              )}

              {position.spx_profit_target === null && (
                <div className="text-xs text-muted-foreground italic">
                  Runner mode - no fixed target
                </div>
              )}
            </div>
          )}

          {isClosed ? (
            <div className="text-sm">
              <p className="text-muted-foreground">Exit Reason</p>
              <p className="font-medium">{position.exit_reason || 'Manual'}</p>
            </div>
          ) : (
            <>
              <div>
                <label className="text-xs text-muted-foreground mb-1 block">Mode</label>
                <Select
                  value={position.management_mode}
                  onChange={handleModeChange}
                  disabled={changing}
                  className="text-sm"
                >
                  {MODES.map(mode => (
                    <option key={mode} value={mode}>{mode}</option>
                  ))}
                </Select>
              </div>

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
                description={`Are you sure you want to close this ${position.option_type.toUpperCase()} position? Current P&L: ${position.pnl_pct > 0 ? '+' : ''}${position.pnl_pct.toFixed(1)}%`}
                confirmText="Close Position"
                cancelText="Keep Open"
                variant="destructive"
                onConfirm={handleClose}
                loading={closing}
              />
            </>
          )}
        </div>
      </CardContent>
    </Card>
    </TooltipProvider>
  )
}
