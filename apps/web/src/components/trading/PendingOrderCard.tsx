import { useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { DirectionBadge } from './DirectionBadge'
import { formatPrice } from '@/lib/utils'
import type { PendingOrder } from '@/stores/usePositionsStore'
import { api } from '@/api/client'
import { Pencil } from 'lucide-react'
import { cn } from '@/lib/utils'

interface PendingOrderCardProps {
  order: PendingOrder
  onCancel?: () => void
  onEdit?: (order: PendingOrder) => void
}

function formatTime(timestamp: string): string {
  const date = new Date(timestamp)
  return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true })
}

export function PendingOrderCard({ order, onCancel, onEdit }: PendingOrderCardProps) {
  const [showCancelConfirm, setShowCancelConfirm] = useState(false)
  const [cancelling, setCancelling] = useState(false)

  const direction = (order.direction || (order.option_type?.toLowerCase() === 'call' ? 'bullish' : 'bearish')) as 'bullish' | 'bearish'
  const entryTime = formatTime(order.opened_at)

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
    <Card className={cn(
      "border-dashed bg-yellow-500/5",
      order.approval_required
        ? "border-red-500 border-2"
        : "border-yellow-500/50"
    )}>
      <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
        <div className="flex flex-col gap-1">
          <CardTitle className="text-sm font-medium flex items-center gap-2">
            <span className="text-yellow-500">PENDING</span>
            <span>{order.ticker}</span>
            <span className={cn(
              "font-bold",
              order.option_type?.toLowerCase() === 'call' ? "text-green-500" : "text-red-500"
            )}>
              {order.option_type?.toUpperCase()}
            </span>
            {order.approval_required && (
              <Badge className="bg-red-600 text-white text-xs">Approval Required</Badge>
            )}
          </CardTitle>
          <div className="text-xs text-muted-foreground">
            Created {entryTime}
          </div>
          <div
            className="text-[10px] text-muted-foreground/60 cursor-pointer hover:text-muted-foreground transition-colors"
            onClick={(e) => {
              e.stopPropagation()
              navigator.clipboard.writeText(order.id)
            }}
            title="Click to copy full ID"
          >
            ID: {order.id.substring(0, 8)}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {order.is_live && order.trading_account && (
            <span className="text-xs px-2 py-0.5 rounded-full border font-semibold bg-blue-500/10 border-blue-500/30 text-blue-600">
              {order.trading_account}
            </span>
          )}
          <DirectionBadge direction={direction} />
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {/* SPX Limit Order - combined line */}
        <div className="flex justify-between items-center">
          <span className="text-sm text-muted-foreground">SPX Limit Order</span>
          <span className="text-lg font-bold text-yellow-500">
            {formatPrice(order.limit_price)}
          </span>
        </div>

        {/* SPX Stop Loss */}
        <div className="flex justify-between items-center text-sm">
          <span className="text-muted-foreground">Stop Loss</span>
          <span className="font-mono font-medium text-red-500">
            {order.spx_stop_loss ? formatPrice(order.spx_stop_loss) : 'None'}
          </span>
        </div>

        {/* SPX Profit Target */}
        <div className="flex justify-between items-center text-sm">
          <span className="text-muted-foreground">Take Profit</span>
          <span className="font-mono font-medium text-green-500">
            {order.spx_profit_target ? formatPrice(order.spx_profit_target) : 'None'}
          </span>
        </div>

        {/* Breakeven */}
        {order.spx_breakeven_price && (
          <div className="flex justify-between items-center text-sm">
            <span className="text-muted-foreground">Breakeven Price</span>
            <span className="font-mono font-medium text-blue-500">
              {formatPrice(order.spx_breakeven_price)}
            </span>
          </div>
        )}

        {/* Action Buttons */}
        <div className="pt-2 flex gap-2">
          <Button
            variant="outline"
            size="sm"
            className="flex-1"
            onClick={() => onEdit?.(order)}
          >
            <Pencil className="w-3 h-3 mr-1" />
            Edit
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="flex-1 text-red-500 border-red-500/30 hover:bg-red-500/10"
            onClick={() => setShowCancelConfirm(true)}
          >
            Cancel
          </Button>
        </div>
      </CardContent>

      <ConfirmDialog
        open={showCancelConfirm}
        onOpenChange={setShowCancelConfirm}
        title="Cancel Pending Order"
        description={`Are you sure you want to cancel this ${direction} limit order at SPX ${formatPrice(order.limit_price)}?`}
        confirmText="Cancel Order"
        cancelText="Keep Order"
        variant="destructive"
        onConfirm={handleCancel}
        loading={cancelling}
      />
    </Card>
  )
}
