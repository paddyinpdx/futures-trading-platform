import { api } from '@/api/client'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { formatPrice } from '@/lib/utils'
import { cn } from '@/lib/utils'
import type { PendingOrder } from '@/stores/usePositionsStore'
import { Pencil } from 'lucide-react'
import { useState } from 'react'
import { DirectionBadge } from './DirectionBadge'

interface PendingOrderCardProps {
  order: PendingOrder
  onCancel?: () => void
  onEdit?: (order: PendingOrder) => void
}

function formatTime(timestamp: string): string {
  const date = new Date(timestamp)
  return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true })
}

/** Get badge text and style for cancelled pending orders */
function getCancellationBadge(
  exitReason: PendingOrder['exit_reason'],
): { text: string; className: string } | null {
  switch (exitReason) {
    case 'cancelled':
      return { text: 'CANCELLED', className: 'bg-red-600 text-white' }
    case 'eod_pending':
      return { text: 'OPEN AT EOD', className: 'bg-red-600 text-white' }
    case 'invalidated':
      return { text: 'INVALIDATED', className: 'bg-red-600 text-white' }
    default:
      return null
  }
}

/** Compute target price from entry price and points offset */
function computeTargetPrice(
  entryPrice: number,
  points: number,
  direction: 'long' | 'short',
): number {
  return direction === 'long' ? entryPrice + points : entryPrice - points
}

/** Compute stop loss price from entry price and points offset */
function computeStopPrice(entryPrice: number, points: number, direction: 'long' | 'short'): number {
  return direction === 'long' ? entryPrice - points : entryPrice + points
}

export function PendingOrderCard({ order, onCancel, onEdit }: PendingOrderCardProps) {
  const [showCancelConfirm, setShowCancelConfirm] = useState(false)
  const [cancelling, setCancelling] = useState(false)

  const direction = order.direction as 'long' | 'short'
  const entryTime = formatTime(order.opened_at ?? '')
  const isCancelled = order.status === 'closed'
  const cancellationBadge = getCancellationBadge(order.exit_reason)

  // Get scale-out targets if available
  const scaleOut = order.exit_settings?.scale_out
  const hasScaleOut = scaleOut?.enabled && scaleOut.targets && scaleOut.targets.length > 0

  const handleCancel = async () => {
    setCancelling(true)
    try {
      await api.cancelPendingOrder(order.id)
      onCancel?.()
    } catch (error) {
      console.error('Failed to cancel order:', error)
    } finally {
      setCancelling(false)
    }
  }

  return (
    <Card
      className={cn(
        'border-dashed',
        isCancelled
          ? 'bg-muted/50 border-muted-foreground/30 opacity-75'
          : order.approval_required
          ? 'bg-yellow-500/5 border-red-500 border-2'
          : 'bg-yellow-500/5 border-yellow-500/50',
      )}
    >
      <CardHeader className='flex flex-row items-start justify-between space-y-0 pb-2'>
        <div className='flex flex-col gap-1'>
          <CardTitle className='text-sm font-medium flex items-center gap-2'>
            {!isCancelled && <span className='text-yellow-500'>PENDING</span>}
            <span>{order.ticker}</span>
            <span
              className={cn(
                'font-bold',
                direction === 'long' ? 'text-green-500' : 'text-red-500',
              )}
            >
              {direction === 'long' ? 'LONG' : 'SHORT'}
            </span>
            {!isCancelled && order.approval_required && (
              <Badge className='bg-red-600 text-white text-xs'>Approval Required</Badge>
            )}
          </CardTitle>
          <div className='text-xs text-muted-foreground'>
            Created {entryTime}
          </div>
          <div
            className='text-[10px] text-muted-foreground/60 cursor-pointer hover:text-muted-foreground transition-colors'
            onClick={(e) => {
              e.stopPropagation()
              navigator.clipboard.writeText(order.id)
            }}
            title='Click to copy full ID'
          >
            ID: {order.id.substring(0, 8)}
          </div>
        </div>
        <div className='flex flex-col items-end gap-1'>
          {isCancelled && cancellationBadge && (
            <Badge className={cn('text-xs', cancellationBadge.className)}>
              {cancellationBadge.text}
            </Badge>
          )}
          <div className='flex items-center gap-2'>
            {order.is_live
              ? (
                <>
                  {order.trading_account && (
                    <span className='text-xs px-2 py-0.5 rounded-full border font-semibold bg-blue-500/10 border-blue-500/30 text-blue-600'>
                      {order.trading_account}
                    </span>
                  )}
                  <span className='text-xs px-2 py-0.5 rounded-full bg-orange-500/10 text-orange-500 border border-orange-500/20 font-semibold'>
                    LIVE
                  </span>
                </>
              )
              : (
                <span className='text-xs px-2 py-0.5 rounded-full bg-yellow-500/10 text-yellow-500 border border-yellow-500/20 font-semibold'>
                  PAPER
                </span>
              )}
            <DirectionBadge direction={direction} />
          </div>
        </div>
      </CardHeader>
      <CardContent className='space-y-3'>
        {/* Limit Order - combined line */}
        <div className='flex justify-between items-center'>
          <span className='text-sm text-muted-foreground'>Limit Order</span>
          <span
            className={cn(
              'text-lg font-bold',
              isCancelled ? 'text-muted-foreground' : 'text-yellow-500',
            )}
          >
            {formatPrice(order.limit_price)}
          </span>
        </div>

        {/* Stop Loss */}
        <div className='flex justify-between items-center text-sm'>
          <span className='text-muted-foreground'>Stop Loss</span>
          <span
            className={cn(
              'font-medium',
              isCancelled ? 'text-muted-foreground' : 'text-red-500',
            )}
          >
            {order.exit_settings?.stop_loss?.initial
              ? formatPrice(
                computeStopPrice(
                  order.limit_price ?? 0,
                  order.exit_settings.stop_loss.initial,
                  direction,
                ),
              )
              : order.price_stop_loss
              ? formatPrice(order.price_stop_loss)
              : 'None'}
          </span>
        </div>

        {/* Scale-Out Targets or Single Profit Target */}
        {hasScaleOut
          ? (
            <div className='space-y-1'>
              <span className='text-sm text-muted-foreground'>Take Profit</span>
              {scaleOut!.targets.map((target, idx) => (
                <div key={idx} className='flex justify-between items-center text-sm pl-2'>
                  <span className='text-muted-foreground/70'>
                    TP{idx + 1} (+{target.points}pts, {target.quantity} qty)
                  </span>
                  <span
                    className={cn(
                      'font-medium',
                      isCancelled ? 'text-muted-foreground' : 'text-green-500',
                    )}
                  >
                    {formatPrice(
                      computeTargetPrice(order.limit_price ?? 0, target.points, direction),
                    )}
                  </span>
                </div>
              ))}
            </div>
          )
          : (
            <div className='flex justify-between items-center text-sm'>
              <span className='text-muted-foreground'>Take Profit</span>
              <span
                className={cn(
                  'font-medium',
                  isCancelled ? 'text-muted-foreground' : 'text-green-500',
                )}
              >
                {order.price_profit_target ? formatPrice(order.price_profit_target) : 'None'}
              </span>
            </div>
          )}

        {/* Action Buttons - only show for active pending orders */}
        {!isCancelled && (
          <div className='pt-2 flex gap-2'>
            <Button
              variant='outline'
              size='sm'
              className='flex-1'
              onClick={() => onEdit?.(order)}
            >
              <Pencil className='w-3 h-3 mr-1' />
              Edit
            </Button>
            <Button
              variant='outline'
              size='sm'
              className='flex-1 text-red-500 border-red-500/30 hover:bg-red-500/10'
              onClick={() => setShowCancelConfirm(true)}
            >
              Cancel
            </Button>
          </div>
        )}
      </CardContent>

      <ConfirmDialog
        open={showCancelConfirm}
        onOpenChange={setShowCancelConfirm}
        title='Cancel Pending Order'
        description={`Are you sure you want to cancel this ${direction} limit order at ${
          formatPrice(order.limit_price)
        }?`}
        confirmText='Cancel Order'
        cancelText='Keep Order'
        variant='destructive'
        onConfirm={handleCancel}
        loading={cancelling}
      />
    </Card>
  )
}
