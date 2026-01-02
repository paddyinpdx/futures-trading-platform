import { useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { DirectionBadge } from './DirectionBadge'
import { formatPrice } from '@/lib/utils'
import type { PendingOrder } from '@/stores/usePositionsStore'
import { api } from '@/api/client'

interface PendingOrderCardProps {
  order: PendingOrder
  onCancel?: () => void
}

function formatTime(timestamp: string): string {
  const date = new Date(timestamp)
  return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true })
}

export function PendingOrderCard({ order, onCancel }: PendingOrderCardProps) {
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
    <Card className="border-dashed border-yellow-500/50 bg-yellow-500/5">
      <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
        <div className="flex flex-col gap-1">
          <CardTitle className="text-sm font-medium flex items-center gap-2">
            <span className="text-yellow-500">PENDING</span>
            <span>{order.ticker} {order.option_type?.toUpperCase()}</span>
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
          {order.schwab_account && (
            <span className={`text-xs px-2 py-0.5 rounded-full border font-semibold ${
              order.schwab_account === 'Demo'
                ? 'bg-yellow-500/10 border-yellow-500/30 text-yellow-600'
                : 'bg-blue-500/10 border-blue-500/30 text-blue-600'
            }`}>
              {order.schwab_account}
            </span>
          )}
          <DirectionBadge direction={direction} />
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {/* Trigger Price */}
        <div className="flex justify-between items-center">
          <span className="text-sm text-muted-foreground">Trigger at SPX</span>
          <span className="text-lg font-bold text-yellow-500">
            {formatPrice(order.limit_price)}
          </span>
        </div>

        {/* Entry Mode */}
        <div className="flex justify-between items-center text-sm">
          <span className="text-muted-foreground">Entry Mode</span>
          <span className="font-medium">
            {order.entry_price_mode === 'limit_spx' ? 'SPX Price' :
             order.entry_price_mode === 'limit_option' ? 'Option Price' :
             order.entry_price_mode || 'SPX Price'}
          </span>
        </div>

        {/* Target Mode */}
        {order.target_mode && (
          <div className="flex justify-between items-center text-sm">
            <span className="text-muted-foreground">Management</span>
            <span className="font-medium">
              {order.target_mode === 'spx_price' ? 'SPX Price Levels' : 'Option % Gains'}
            </span>
          </div>
        )}

        {/* SPX Stop Loss */}
        {order.spx_stop_loss && (
          <div className="flex justify-between items-center text-sm">
            <span className="text-muted-foreground">Stop Loss</span>
            <span className="font-mono font-medium text-red-500">
              {formatPrice(order.spx_stop_loss)}
            </span>
          </div>
        )}

        {/* SPX Profit Target */}
        {order.spx_profit_target && (
          <div className="flex justify-between items-center text-sm">
            <span className="text-muted-foreground">Profit Target</span>
            <span className="font-mono font-medium text-green-500">
              {formatPrice(order.spx_profit_target)}
            </span>
          </div>
        )}

        {/* Breakeven */}
        {order.spx_breakeven_price && (
          <div className="flex justify-between items-center text-sm">
            <span className="text-muted-foreground">Breakeven Price</span>
            <span className="font-mono font-medium text-blue-500">
              {formatPrice(order.spx_breakeven_price)}
            </span>
          </div>
        )}

        {/* Cancel Button */}
        <div className="pt-2">
          <Button
            variant="outline"
            size="sm"
            className="w-full text-red-500 border-red-500/30 hover:bg-red-500/10"
            onClick={() => setShowCancelConfirm(true)}
          >
            Cancel Order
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
