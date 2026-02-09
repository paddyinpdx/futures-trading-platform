import { api } from '@/api/client'
import type { PartialExit, Position, ScaleOutTarget } from '@/api/types'
import { QualificationTable, type QualificationTrace } from '@/components/alerts/QualificationTable'
import { PriceAge } from '@/components/common/PriceAge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { cn, formatPrice } from '@/lib/utils'
import { getAlertTypeBadgeClasses } from '@/utils/alertTypes'
import { formatExitReason, getExitReasonColor } from '@/utils/exitReasons'
import { FileText } from 'lucide-react'
import { useState } from 'react'
import { PnLDisplay } from './PnLDisplay'
import { PriceTargetEditor } from './PriceTargetEditor'
import { TradeLogsDialog } from './TradeLogsDialog'

// Check if trade has scale-out data
function isScaleOutTrade(position: Position): boolean {
  const hasPartialExits = (position.partial_exits?.length ?? 0) > 0
  const hasMultipleExits = (position.exits?.length ?? 0) > 1
  const hasRemainingDiff = position.initial_quantity !== undefined
    && position.remaining_quantity !== undefined
    && position.initial_quantity !== position.remaining_quantity
  return hasPartialExits || hasMultipleExits || hasRemainingDiff
}

// Calculate points difference based on direction
function calculatePoints(entryPrice: number, exitPrice: number, direction: string): number {
  return direction === 'long' ? exitPrice - entryPrice : entryPrice - exitPrice
}

// Format points with sign (points calculated by API)
function formatPoints(points: number | null | undefined): string {
  if (points == null) return '+0.00 pts'
  const sign = points >= 0 ? '+' : ''
  return `${sign}${points.toFixed(2)} pts`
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

export function PositionCard({ position, onClose, isClosed = false }: PositionCardProps) {
  const [showCloseConfirm, setShowCloseConfirm] = useState(false)
  const [closing, setClosing] = useState(false)
  const [showPriceEditor, setShowPriceEditor] = useState(false)
  const [priceEditorMode, setPriceEditorMode] = useState<'target' | 'stop'>('target')
  const [showLogs, setShowLogs] = useState(false)
  const [showQualification, setShowQualification] = useState(false)

  const direction = position.direction
  // For closed trades with exits breakdown, hide redundant Exit/Target/Stop/ExitReason sections
  const hasExitsBreakdown = isClosed && position.exits && position.exits.length >= 1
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
      <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
        <div className='flex flex-col gap-1'>
          <CardTitle className='text-sm font-medium flex items-center gap-2'>
            <span>{position.ticker}</span>
            {/* Show position fraction for scale-out trades, otherwise just quantity */}
            {isScaleOutTrade(position) && !isClosed
              ? (
                <span className='text-muted-foreground'>
                  {position.remaining_quantity ?? position.quantity}/{position.initial_quantity
                    ?? position.quantity}
                </span>
              )
              : (
                <span className='text-muted-foreground'>
                  ×{position.initial_quantity ?? position.quantity}
                </span>
              )}
            <span className={direction === 'long' ? 'text-green-500' : 'text-red-500'}>
              {direction === 'long' ? 'LONG' : 'SHORT'}
            </span>
          </CardTitle>
          <div className='text-xs text-muted-foreground'>
            {isClosed
              ? `${entryTime} - ${exitTime} • ${duration}`
              : `${entryTime} • ${formatDuration(position.opened_at)}`}
          </div>
          <div className='flex items-center gap-2'>
            <div
              className='text-[10px] text-muted-foreground/60 cursor-pointer hover:text-muted-foreground transition-colors'
              onClick={(e) => {
                e.stopPropagation()
                navigator.clipboard.writeText(position.id)
              }}
              title='Click to copy full ID'
            >
              ID: {position.id.substring(0, 8)}
            </div>
            <button
              onClick={(e) => {
                e.stopPropagation()
                setShowLogs(true)
              }}
              className='text-muted-foreground/60 hover:text-muted-foreground transition-colors'
              title='View trade logs'
            >
              <FileText className='h-3.5 w-3.5' />
            </button>
          </div>
        </div>
        <div className='flex items-center gap-2'>
          {position.price_source === 'simulated' && (
            <span className='text-xs px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-500 border border-blue-500/20 font-semibold'>
              SIM
            </span>
          )}
          {position.is_live && position.trading_account && (
            <span className='text-xs px-2 py-0.5 rounded-full border font-semibold bg-blue-500/10 border-blue-500/30 text-blue-600'>
              {position.trading_account}
            </span>
          )}
          {position.is_live && (
            <span className='text-xs px-2 py-0.5 rounded-full bg-orange-500/10 text-orange-500 border border-orange-500/20 font-semibold'>
              LIVE
            </span>
          )}
          {position.alert_source
            ? (() => {
              const badge = getAlertTypeBadgeClasses(position.alert_source, direction)
              return (
                <span
                  className={cn(
                    'inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium border',
                    badge.bgColor,
                    badge.textColor,
                    badge.borderColor,
                  )}
                >
                  {badge.icon}
                  <span className='ml-1'>{badge.label}</span>
                </span>
              )
            })()
            : (
              <span className='inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium bg-slate-500/20 text-slate-400 border border-slate-500/30'>
                Manual
              </span>
            )}
          {(() => {
            const qualDetails = position.qualification_details
            const qualTrace = qualDetails?.qualification_trace
            if (!qualTrace) return null
            const qualAction = (qualDetails as Record<string, unknown>)?.action
            const qualIsPass = qualAction === 'trade'
            return (
              <button
                onClick={() => setShowQualification(true)}
                className={cn(
                  'px-2 py-0.5 rounded-full text-[10px] font-bold whitespace-nowrap border cursor-pointer transition-colors',
                  qualIsPass
                    ? 'bg-green-500/20 text-green-600 dark:text-green-400 border-green-500/30 hover:bg-green-500/30'
                    : 'bg-red-500/20 text-red-600 dark:text-red-400 border-red-500/30 hover:bg-red-500/30',
                )}
                title='View qualification details'
              >
                {qualIsPass ? 'Qual ✓' : 'Qual ✗'}
              </button>
            )
          })()}
        </div>
      </CardHeader>
      <CardContent>
        <div className='space-y-3'>
          <div className='flex items-baseline justify-between'>
            <div className='flex flex-col'>
              <span className='text-2xl font-bold'>
                <PnLDisplay value={position.pnl_dollars} type='currency' />
              </span>
              {!isClosed && (
                <PriceAge
                  timestamp={position.price_updated_at}
                  staleThreshold={90}
                  className='mt-0.5'
                />
              )}
            </div>
            <span className='text-sm text-muted-foreground'>
              {/* Show points change for futures (calculated by API) */}
              <span className={position.pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}>
                {formatPoints(position.points)}
              </span>
            </span>
          </div>

          {/* Peak & Drawdown */}
          <div className='flex items-center justify-between text-xs border-t pt-2'>
            <div className='flex items-center gap-1'>
              <span className='text-muted-foreground'>Peak:</span>
              <span className='font-medium text-green-500'>
                {/* Show points */}
                {`${((position.peak_pnl_pct / 100) * position.entry_price).toFixed(1)} pts`}
              </span>
            </div>
            <div className='flex items-center gap-1'>
              <span className='text-muted-foreground'>Drawdown:</span>
              <span className='font-medium text-red-500'>
                {/* Show points */}
                {`${((position.max_drawdown_pct / 100) * position.entry_price).toFixed(1)} pts`}
              </span>
            </div>
          </div>

          {/* Scale-out: Partial Exits for open trades */}
          {!isClosed && isScaleOutTrade(position) && position.partial_exits
            && position.partial_exits.length > 0 && (
            <div className='border-t pt-2'>
              <div className='text-xs text-muted-foreground mb-1'>Partial Exits</div>
              <div className='space-y-1'>
                {position.partial_exits.map((exit: PartialExit) => (
                  <div key={exit.sequence} className='flex items-center justify-between text-xs'>
                    <div className='flex items-center gap-2'>
                      <span className='text-muted-foreground'>{exit.quantity}×</span>
                      <span>${formatPrice(exit.exit_price)}</span>
                      <span className={getExitReasonColor(exit.exit_reason)}>
                        {formatExitReason(exit.exit_reason)}
                      </span>
                    </div>
                    <div className='flex items-center gap-2'>
                      <span className={exit.points >= 0 ? 'text-green-500' : 'text-red-500'}>
                        {exit.points >= 0 ? '+' : ''}
                        {exit.points.toFixed(2)} pts
                      </span>
                      <span className={exit.pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}>
                        {exit.pnl_dollars >= 0 ? '+' : ''}${exit.pnl_dollars.toFixed(2)}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
              {/* Split P&L: Realized + Unrealized */}
              {position.realized_pnl_dollars !== undefined && (
                <div className='mt-2 pt-2 border-t border-dashed text-xs space-y-1'>
                  <div className='flex justify-between'>
                    <span className='text-muted-foreground'>Realized:</span>
                    <span
                      className={position.realized_pnl_dollars >= 0
                        ? 'text-green-500/80'
                        : 'text-red-500/80'}
                    >
                      {position.realized_pnl_dollars >= 0 ? '+' : ''}${position.realized_pnl_dollars
                        .toFixed(2)}
                    </span>
                  </div>
                  <div className='flex justify-between'>
                    <span className='text-muted-foreground'>Unrealized:</span>
                    <span
                      className={(position.pnl_dollars - position.realized_pnl_dollars) >= 0
                        ? 'text-green-500'
                        : 'text-red-500'}
                    >
                      {(position.pnl_dollars - position.realized_pnl_dollars) >= 0
                        ? '+'
                        : ''}${(position.pnl_dollars - position.realized_pnl_dollars).toFixed(2)}
                    </span>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Scale-out: Exits breakdown for closed trades */}
          {isClosed && position.exits && position.exits.length >= 1 && (
            <div className='border-t pt-2'>
              <div className='text-xs text-muted-foreground mb-1'>
                {position.initial_quantity ?? position.quantity} contracts, {position.exits.length}
                {' '}
                {position.exits.length === 1 ? 'exit' : 'exits'}
              </div>
              <div className='space-y-1'>
                {position.exits.map((exit: PartialExit) => (
                  <div key={exit.sequence} className='flex items-center justify-between text-xs'>
                    <div className='flex items-center gap-2'>
                      <span className='text-muted-foreground'>{exit.quantity}×</span>
                      <span>${formatPrice(exit.exit_price)}</span>
                      <span className={getExitReasonColor(exit.exit_reason)}>
                        {formatExitReason(exit.exit_reason)}
                      </span>
                    </div>
                    <div className='flex items-center gap-2'>
                      <span className={exit.points >= 0 ? 'text-green-500' : 'text-red-500'}>
                        {exit.points >= 0 ? '+' : ''}
                        {exit.points.toFixed(2)} pts
                      </span>
                      <span className={exit.pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}>
                        {exit.pnl_dollars >= 0 ? '+' : ''}${exit.pnl_dollars.toFixed(2)}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className='grid grid-cols-2 gap-2 text-sm'>
            {/* Row 1: Trade Alert */}
            <div>
              <p className='text-muted-foreground'>Trade Alert</p>
              {position.manual
                ? (
                  <div className='font-medium text-muted-foreground italic'>
                    Manual
                  </div>
                )
                : (
                  <div className='font-medium'>
                    {position.alert_source ?? 'N/A'}
                  </div>
                )}
            </div>
            <div></div>

            {/* Row 2: Entry and Exit (Exit only shown for closed trades without exits breakdown) */}
            <div>
              <div className='text-muted-foreground'>Entry</div>
              <p className='font-medium'>${formatPrice(position.entry_price)}</p>
            </div>
            {isClosed && !hasExitsBreakdown && (
              <div>
                <div className='text-muted-foreground'>Exit</div>
                <p className='font-medium'>
                  <span className='flex items-center gap-1'>
                    ${formatPrice(position.exit_price ?? 0)}
                    <span
                      className={`text-xs ${
                        calculatePoints(
                            position.entry_price,
                            position.exit_price ?? position.entry_price,
                            direction,
                          ) >= 0
                          ? 'text-green-500'
                          : 'text-red-500'
                      }`}
                    >
                      ({formatPoints(
                        calculatePoints(
                          position.entry_price,
                          position.exit_price ?? position.entry_price,
                          direction,
                        ),
                      )})
                    </span>
                  </span>
                </p>
              </div>
            )}

            {/* Row 3: Target and Stop - tiered or inline for open, 2-column for closed */}
            {!isClosed && position.scale_out_targets && position.scale_out_targets.length > 0
              ? (
                // Tiered targets display
                <div className='col-span-2 space-y-2 text-sm'>
                  <div>
                    <div className='flex items-center gap-2 mb-1'>
                      <span className='text-muted-foreground'>Targets:</span>
                      <button
                        onClick={() => {
                          setPriceEditorMode('target')
                          setShowPriceEditor(true)
                        }}
                        className='px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap'
                        title='Edit targets'
                      >
                        Edit
                      </button>
                    </div>
                    <div className='space-y-0.5 ml-2'>
                      {position.scale_out_targets.map((target: ScaleOutTarget, idx: number) => (
                        <div key={idx} className='flex items-center gap-2 text-xs'>
                          <span className='text-muted-foreground w-6'>{target.quantity}×</span>
                          <span className='text-green-500 font-medium'>
                            ${target.price.toFixed(2)}
                          </span>
                          <span className='text-muted-foreground'>({target.points} pts)</span>
                        </div>
                      ))}
                    </div>
                  </div>
                  <div className='flex items-center gap-2'>
                    <span className='text-muted-foreground'>Stop Loss:</span>
                    <span
                      className={`font-medium ${
                        position.breakeven_triggered ? 'text-blue-500' : 'text-red-500'
                      }`}
                    >
                      {position.breakeven_triggered
                        ? `$${(position.price_breakeven ?? position.entry_price).toFixed(2)}`
                        : position.price_stop_loss
                        ? `$${position.price_stop_loss.toFixed(2)}`
                        : position.stop_loss
                        ? `${position.stop_loss}%`
                        : 'None'}
                    </span>
                    {position.breakeven_triggered && (
                      <span className='text-xs px-1.5 py-0.5 rounded bg-blue-500/10 text-blue-500 border border-blue-500/20'>
                        BE
                      </span>
                    )}
                    <button
                      onClick={() => {
                        setPriceEditorMode('stop')
                        setShowPriceEditor(true)
                      }}
                      className='px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap'
                      title='Set stop loss'
                    >
                      Edit
                    </button>
                  </div>
                </div>
              )
              : !isClosed && (
                // Single target inline display
                <div className='col-span-2 flex items-center gap-4 text-sm'>
                  <div className='flex items-center gap-2'>
                    <span className='text-muted-foreground'>Target:</span>
                    <span className='font-medium text-green-500'>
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
                      className='px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap'
                      title='Set profit target'
                    >
                      Edit
                    </button>
                  </div>
                  <div className='flex items-center gap-2'>
                    <span className='text-muted-foreground'>Stop:</span>
                    <span
                      className={`font-medium ${
                        position.breakeven_triggered ? 'text-blue-500' : 'text-red-500'
                      }`}
                    >
                      {position.breakeven_triggered
                        ? `$${(position.price_breakeven ?? position.entry_price).toFixed(2)}`
                        : position.price_stop_loss
                        ? `$${position.price_stop_loss.toFixed(2)}`
                        : position.stop_loss
                        ? `${position.stop_loss}%`
                        : 'None'}
                    </span>
                    {position.breakeven_triggered && (
                      <span className='text-xs px-1.5 py-0.5 rounded bg-blue-500/10 text-blue-500 border border-blue-500/20'>
                        BE
                      </span>
                    )}
                    <button
                      onClick={() => {
                        setPriceEditorMode('stop')
                        setShowPriceEditor(true)
                      }}
                      className='px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap'
                      title='Set stop loss'
                    >
                      Edit
                    </button>
                  </div>
                </div>
              )}
            {isClosed && !hasExitsBreakdown && (
              <>
                <div>
                  <p className='text-muted-foreground'>Target</p>
                  <p className='font-medium text-green-500'>
                    {position.price_profit_target
                      ? (
                        <>
                          ${position.price_profit_target.toFixed(2)}
                          <span
                            className={`text-xs ml-1 ${
                              calculatePoints(
                                  position.entry_price,
                                  position.price_profit_target,
                                  position.direction,
                                ) >= 0
                                ? 'text-green-500'
                                : 'text-red-500'
                            }`}
                          >
                            ({formatPoints(
                              calculatePoints(
                                position.entry_price,
                                position.price_profit_target,
                                position.direction,
                              ),
                            )})
                          </span>
                        </>
                      )
                      : position.profit_target
                      ? `${position.profit_target}%`
                      : 'None'}
                  </p>
                </div>
                <div>
                  <p className='text-muted-foreground'>Stop Loss</p>
                  <div className='flex items-center gap-2'>
                    <span
                      className={`font-medium ${
                        position.breakeven_triggered ? 'text-blue-500' : 'text-red-500'
                      }`}
                    >
                      {position.price_stop_loss
                        ? (
                          <>
                            ${position.price_stop_loss.toFixed(2)}
                            <span
                              className={`text-xs ml-1 ${
                                calculatePoints(
                                    position.entry_price,
                                    position.price_stop_loss,
                                    position.direction,
                                  ) >= 0
                                  ? 'text-green-500'
                                  : 'text-red-500'
                              }`}
                            >
                              ({formatPoints(
                                calculatePoints(
                                  position.entry_price,
                                  position.price_stop_loss,
                                  position.direction,
                                ),
                              )})
                            </span>
                          </>
                        )
                        : position.breakeven_triggered
                        ? 'BE'
                        : position.stop_loss
                        ? `${position.stop_loss}%`
                        : 'None'}
                    </span>
                    {(position.exit_reason === 'breakeven'
                      || position.exit_reason === 'runner_be_exit') && (
                      <span className='text-xs px-1.5 py-0.5 rounded bg-blue-500/10 text-blue-500 border border-blue-500/20'>
                        {position.exit_reason === 'runner_be_exit' ? 'Runner BE' : 'BE'}
                      </span>
                    )}
                  </div>
                </div>
              </>
            )}
          </div>

          {isClosed && !hasExitsBreakdown
            ? (
              <div className='text-sm'>
                <p className='text-muted-foreground'>Exit Reason</p>
                <p className={cn('font-medium', getExitReasonColor(position.exit_reason || ''))}>
                  {formatExitReason(position.exit_reason || '')}
                </p>
              </div>
            )
            : !isClosed
            ? (
              <>
                <Button
                  variant='destructive'
                  size='sm'
                  className='w-full'
                  onClick={() => setShowCloseConfirm(true)}
                >
                  Close Position
                </Button>

                <ConfirmDialog
                  open={showCloseConfirm}
                  onOpenChange={setShowCloseConfirm}
                  title='Close Position'
                  description={`Are you sure you want to close this ${position.ticker} ${
                    direction === 'long' ? 'LONG' : 'SHORT'
                  } position?`}
                  confirmText='Close Position'
                  cancelText='Keep Open'
                  variant='destructive'
                  onConfirm={handleClose}
                  loading={closing}
                />

                <PriceTargetEditor
                  isOpen={showPriceEditor}
                  onClose={() => setShowPriceEditor(false)}
                  tradeId={position.id}
                  ticker={position.ticker}
                  currentPrice={position.current_price || position.entry_price}
                  direction={direction}
                  currentTarget={position.price_profit_target}
                  currentStop={position.price_stop_loss}
                  initialMode={priceEditorMode}
                  emaLevel={position.ema_level}
                  emaExitEnabled={position.ema_exit_enabled}
                  onUpdate={() => onClose?.()}
                />
              </>
            )
            : null}
        </div>
      </CardContent>

      <TradeLogsDialog
        isOpen={showLogs}
        onClose={() => setShowLogs(false)}
        tradeId={position.id}
        ticker={position.ticker}
      />

      {position.qualification_details?.qualification_trace && (
        <QualificationTable
          trace={position.qualification_details.qualification_trace as QualificationTrace}
          isOpen={showQualification}
          onClose={() => setShowQualification(false)}
          ticker={position.ticker}
        />
      )}
    </Card>
  )
}
