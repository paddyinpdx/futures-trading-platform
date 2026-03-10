import { api } from '@/api/client'
import { PriceTargetEditor } from '@/components/trading/PriceTargetEditor'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useSystemStore } from '@/stores/useSystemStore'
import { useEffect, useState } from 'react'
import { toast } from 'sonner'

interface PendingOrderValues {
  id: string
  ticker: string
  direction: 'long' | 'short'
  limit_price: number
  price_stop_loss?: number | null
  price_profit_target?: number | null
  trading_account?: string
}

interface ManualTradeDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  editingOrder?: PendingOrderValues | null
}

// Fallback prices when price feed is not running (e.g., localhost)
const FALLBACK_PRICES: Record<string, number> = { MES: 6900, MNQ: 25000 }

export function ManualTradeDialog({ open, onOpenChange, editingOrder }: ManualTradeDialogProps) {
  const { tickerPrices, activeProfileTicker } = useSystemStore()
  const [direction, setDirection] = useState<'long' | 'short'>('long')
  const [limitPrice, setLimitPrice] = useState<string>('')
  const [quantity, setQuantity] = useState<number>(1)
  const [submitting, setSubmitting] = useState(false)
  const [showConfirmation, setShowConfirmation] = useState(false)

  // Use active profile ticker — no manual ticker selection
  const ticker = activeProfileTicker || 'MES'
  // Exit settings
  const [profitTargets, setProfitTargets] = useState<
    { points: number; quantity: number }[] | null
  >(null)
  const [stopLossPrice, setStopLossPrice] = useState<number | null>(null)
  const [showTargetEditor, setShowTargetEditor] = useState(false)
  const [showStopEditor, setShowStopEditor] = useState(false)

  // Get current price for selected ticker (with fallback for no price feed)
  const currentPrice = tickerPrices?.[ticker]?.current || FALLBACK_PRICES[ticker] || null

  // Fetch profile defaults and pre-populate price when dialog opens
  useEffect(() => {
    if (open && !editingOrder) {
      api.getActiveProfile().then((profile) => {
        const profileQty = profile.settings?.position?.quantity
        if (profileQty && profileQty > 0) {
          setQuantity(profileQty)
        }
      }).catch(() => {})
      // Pre-populate limit price from current price (already includes fallback)
      if (currentPrice && currentPrice > 0) {
        setLimitPrice(currentPrice.toFixed(2))
      }
    }
  }, [open]) // eslint-disable-line react-hooks/exhaustive-deps

  // Pre-populate form when editing a pending order
  useEffect(() => {
    if (editingOrder && open) {
      setDirection(editingOrder.direction)
      setLimitPrice(editingOrder.limit_price.toString())
      setStopLossPrice(editingOrder.price_stop_loss ?? null)
      setProfitTargets(null) // TODO: pre-populate from pending order if needed
    }
  }, [editingOrder, open])

  const handleInitialSubmit = () => {
    if (!limitPrice) {
      toast.error('Please enter a limit price')
      return
    }

    const price = parseFloat(limitPrice)
    if (isNaN(price) || price <= 0) {
      toast.error('Invalid limit price')
      return
    }

    setShowConfirmation(true)
  }

  const handleFinalConfirm = async () => {
    const price = parseFloat(limitPrice)
    if (isNaN(price) || price <= 0) return

    // Validate stop loss direction
    if (stopLossPrice) {
      if (direction === 'long' && stopLossPrice >= price) {
        toast.error('For long positions, stop must be below entry price')
        return
      }
      if (direction === 'short' && stopLossPrice <= price) {
        toast.error('For short positions, stop must be above entry price')
        return
      }
    }

    setSubmitting(true)
    try {
      if (editingOrder) {
        // Update existing pending order
        await api.updatePendingOrder(editingOrder.id, {
          direction,
          limit_price: price,
          price_stop_loss: stopLossPrice,
        })
        toast.success('Pending order updated')
      } else {
        // Create new trade
        await api.openManualTrade({
          ticker,
          direction,
          price,
          quantity,
          targets: profitTargets ?? undefined,
          price_stop_loss: stopLossPrice ?? undefined,
        })
        toast.success(
          `${direction === 'long' ? 'Long' : 'Short'} position opened on ${ticker} at $${
            price.toFixed(2)
          }`,
        )
      }
      onOpenChange(false)
      setShowConfirmation(false)
      // Reset form
      setDirection('long')
      setQuantity(1)
      setProfitTargets(null)
      setStopLossPrice(null)
      setLimitPrice('')
    } catch (error) {
      console.error(
        editingOrder ? 'Failed to update pending order:' : 'Failed to open manual trade:',
        error,
      )
      toast.error(editingOrder ? 'Failed to update order' : 'Failed to open trade')
    } finally {
      setSubmitting(false)
    }
  }

  const handleDialogClose = (open: boolean) => {
    if (!open) {
      setShowConfirmation(false)
      setLimitPrice('')
      setQuantity(1)
      setProfitTargets(null)
      setStopLossPrice(null)
    }
    onOpenChange(open)
  }

  if (showConfirmation) {
    const price = parseFloat(limitPrice)
    return (
      <Dialog open={open} onOpenChange={handleDialogClose}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{editingOrder ? 'Confirm Changes' : 'Confirm Trade'}</DialogTitle>
            <DialogDescription>
              {editingOrder
                ? 'Review your changes before saving'
                : 'Review your order before submitting'}
            </DialogDescription>
          </DialogHeader>

          <div className='space-y-4 py-4'>
            <div className='bg-yellow-500/10 border border-yellow-500/30 rounded-md p-4'>
              <div className='text-sm font-semibold text-yellow-600 mb-2'>Order Preview</div>
              <div className='space-y-2 text-sm'>
                <div className='flex justify-between'>
                  <span className='text-muted-foreground'>Ticker</span>
                  <span className='font-mono font-medium'>{ticker}</span>
                </div>
                <div className='flex justify-between'>
                  <span className='text-muted-foreground'>Quantity</span>
                  <span className='font-mono font-medium'>{quantity}</span>
                </div>
                <div className='flex justify-between'>
                  <span className='text-muted-foreground'>Direction</span>
                  <span
                    className={`font-medium ${
                      direction === 'long' ? 'text-green-500' : 'text-red-500'
                    }`}
                  >
                    {direction === 'long' ? 'LONG' : 'SHORT'}
                  </span>
                </div>
                <div className='flex justify-between'>
                  <span className='text-muted-foreground'>Limit Price</span>
                  <span className='font-mono font-medium'>${price.toFixed(2)}</span>
                </div>
                {stopLossPrice && (
                  <div className='flex justify-between'>
                    <span className='text-muted-foreground'>Stop Loss</span>
                    <span className='font-mono font-medium text-red-500'>
                      ${stopLossPrice.toFixed(2)}
                    </span>
                  </div>
                )}
                {profitTargets
                  && profitTargets.map((t, i) => (
                    <div key={i} className='flex justify-between'>
                      <span className='text-muted-foreground'>
                        {i === 0 ? 'Profit Target' : 'Remainder Target'}
                      </span>
                      <span className='font-mono font-medium text-green-500'>
                        {t.quantity}× @ +{t.points.toFixed(1)} pts
                      </span>
                    </div>
                  ))}
              </div>
            </div>
          </div>

          <DialogFooter>
            <Button
              variant='outline'
              onClick={() => setShowConfirmation(false)}
              disabled={submitting}
            >
              Back
            </Button>
            <Button
              onClick={handleFinalConfirm}
              disabled={submitting}
              className='bg-green-600 hover:bg-green-700 text-white'
            >
              {submitting ? 'Submitting...' : 'Confirm & Submit'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    )
  }

  return (
    <Dialog open={open} onOpenChange={handleDialogClose}>
      <DialogContent className='min-w-[480px]'>
        <DialogHeader>
          <DialogTitle>
            {editingOrder ? 'Edit Pending Order' : `Open ${ticker} Position`}
          </DialogTitle>
        </DialogHeader>

        <div className='space-y-6 py-4'>
          {/* Direction Selection */}
          <div>
            <label className='text-sm font-medium mb-2 block'>Direction</label>
            <div className='grid grid-cols-2 gap-2'>
              <button
                type='button'
                onClick={() => setDirection('long')}
                className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                  direction === 'long'
                    ? 'border-green-500 bg-green-500/10 text-green-500'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                Long
              </button>
              <button
                type='button'
                onClick={() => setDirection('short')}
                className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                  direction === 'short'
                    ? 'border-red-500 bg-red-500/10 text-red-500'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                Short
              </button>
            </div>
          </div>

          {/* Quantity & Limit Price */}
          <div className='flex items-end justify-between'>
            <div>
              <label className='text-sm font-medium mb-2 block'>Quantity</label>
              <input
                type='number'
                min='1'
                step='1'
                value={quantity}
                onChange={(e) => setQuantity(Math.max(1, parseInt(e.target.value) || 1))}
                className='w-20 px-3 py-2 bg-background border rounded-md text-sm font-mono'
              />
            </div>
            <div>
              <label className='text-sm font-medium mb-2 block'>Limit Price</label>
              <div className='flex items-center gap-2'>
                <span className='text-sm'>$</span>
                <input
                  type='number'
                  step='0.25'
                  value={limitPrice}
                  onChange={(e) => setLimitPrice(e.target.value)}
                  placeholder={currentPrice ? `${currentPrice.toFixed(2)}` : 'Price'}
                  className='w-28 px-3 py-2 bg-background border rounded-md text-sm font-mono'
                />
              </div>
            </div>
          </div>

          {/* Targets & Stop */}
          {(() => {
            const entryPrice = parseFloat(limitPrice) || currentPrice || 0
            const hasPrice = entryPrice > 0
            return (
              <>
                <div className='grid grid-cols-2 gap-2 text-sm'>
                  <div>
                    <div className='flex items-center gap-2 mb-1'>
                      <span className='text-muted-foreground'>Targets:</span>
                      <button
                        type='button'
                        onClick={() => hasPrice && setShowTargetEditor(true)}
                        disabled={!hasPrice}
                        title={hasPrice ? undefined : 'An entry price is required'}
                        className={`px-2 py-0.5 rounded text-[10px] border font-medium whitespace-nowrap ${
                          hasPrice
                            ? 'bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border-blue-500/20'
                            : 'bg-muted text-muted-foreground border-border cursor-not-allowed'
                        }`}
                      >
                        Edit
                      </button>
                    </div>
                    <div className='text-xs ml-2'>
                      {profitTargets
                        ? profitTargets.map((t, i) => (
                          <div key={i} className='font-medium'>
                            {t.quantity}× @ +{t.points.toFixed(1)} pts
                          </div>
                        ))
                        : (
                          <span className='text-muted-foreground'>
                            {hasPrice ? 'None' : 'An entry price is required'}
                          </span>
                        )}
                    </div>
                  </div>
                  <div className='text-right'>
                    <div className='flex items-center justify-end gap-2 mb-1'>
                      <span className='text-muted-foreground'>Stop:</span>
                      <button
                        type='button'
                        onClick={() => hasPrice && setShowStopEditor(true)}
                        disabled={!hasPrice}
                        title={hasPrice ? undefined : 'An entry price is required'}
                        className={`px-2 py-0.5 rounded text-[10px] border font-medium whitespace-nowrap ${
                          hasPrice
                            ? 'bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border-blue-500/20'
                            : 'bg-muted text-muted-foreground border-border cursor-not-allowed'
                        }`}
                      >
                        Edit
                      </button>
                    </div>
                    <div className='flex items-center justify-end gap-1 text-xs'>
                      {stopLossPrice
                        ? <span className='font-medium'>${stopLossPrice.toFixed(2)}</span>
                        : (
                          <span className='text-muted-foreground'>
                            {hasPrice ? 'None' : 'An entry price is required'}
                          </span>
                        )}
                    </div>
                  </div>
                </div>

                {/* Price Target/Stop Editors */}
                <PriceTargetEditor
                  isOpen={showTargetEditor}
                  onClose={() => setShowTargetEditor(false)}
                  ticker={ticker}
                  currentPrice={entryPrice}
                  direction={direction}
                  entryPrice={entryPrice}
                  initialMode='target'
                  initialQuantity={quantity}
                  initialTargets={profitTargets ?? undefined}
                  onSelect={(config) => setProfitTargets(config?.targets ?? null)}
                />
                <PriceTargetEditor
                  isOpen={showStopEditor}
                  onClose={() => setShowStopEditor(false)}
                  ticker={ticker}
                  currentPrice={entryPrice}
                  direction={direction}
                  initialMode='stop'
                  currentStop={stopLossPrice}
                  onSelect={(config) => setStopLossPrice(config?.stopPrice ?? null)}
                />
              </>
            )
          })()}
        </div>

        <DialogFooter>
          <Button
            variant='outline'
            onClick={() => handleDialogClose(false)}
            disabled={submitting}
          >
            Cancel
          </Button>
          <Button
            onClick={handleInitialSubmit}
            disabled={!limitPrice || submitting}
            className='bg-green-600 hover:bg-green-700 text-white'
          >
            Review Order
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
