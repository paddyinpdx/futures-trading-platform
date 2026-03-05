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

const SUPPORTED_TICKERS = ['MES', 'MNQ'] as const
type SupportedTicker = typeof SUPPORTED_TICKERS[number]

export function ManualTradeDialog({ open, onOpenChange, editingOrder }: ManualTradeDialogProps) {
  const { tickerPrices, activeProfileTicker } = useSystemStore()
  const [direction, setDirection] = useState<'long' | 'short'>('long')
  const [limitPrice, setLimitPrice] = useState<string>('')
  const [submitting, setSubmitting] = useState(false)
  const [showConfirmation, setShowConfirmation] = useState(false)

  // Ticker and account — default to active profile ticker
  const [ticker, setTicker] = useState<SupportedTicker>(
    (activeProfileTicker as SupportedTicker) || 'MES',
  )
  const [account, setAccount] = useState<string>('')

  // Exit settings
  const [scaleOutTargets, setScaleOutTargets] = useState<
    { points: number; quantity: number }[] | null
  >(null)
  const [stopLossPrice, setStopLossPrice] = useState<number | null>(null)
  const [showTargetEditor, setShowTargetEditor] = useState(false)
  const [showStopEditor, setShowStopEditor] = useState(false)

  // Get current price for selected ticker
  const currentPrice = tickerPrices?.[ticker]?.current || null

  // Fetch active account when dialog opens
  useEffect(() => {
    if (!open) return
    api.getAccounts()
      .then((data) => setAccount(data.active_account))
      .catch(() => toast.error('Failed to load account'))
  }, [open])

  // Sync ticker with active profile when dialog opens (not editing)
  useEffect(() => {
    if (open && !editingOrder && activeProfileTicker) {
      setTicker(activeProfileTicker as SupportedTicker)
    }
  }, [open, editingOrder, activeProfileTicker])

  // Pre-populate form when editing a pending order
  useEffect(() => {
    if (editingOrder && open) {
      setDirection(editingOrder.direction)
      if (SUPPORTED_TICKERS.includes(editingOrder.ticker as SupportedTicker)) {
        setTicker(editingOrder.ticker as SupportedTicker)
      }
      setLimitPrice(editingOrder.limit_price.toString())
      setStopLossPrice(editingOrder.price_stop_loss ?? null)
      setScaleOutTargets(null) // TODO: pre-populate from pending order if needed
      if (editingOrder.trading_account) {
        setAccount(editingOrder.trading_account)
      }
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

    console.log('=== Trade Request Preview ===')
    console.log('Ticker:', ticker)
    console.log('Direction:', direction)
    console.log('Limit Price:', price)
    console.log('Account:', account)
    console.log('================================')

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
          account,
          direction,
          price,
          scale_out_targets: scaleOutTargets ?? undefined,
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
      setTicker('MES')
      setScaleOutTargets(null)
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
      setScaleOutTargets(null)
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
                {scaleOutTargets
                  && scaleOutTargets.map((t, i) => (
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
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{editingOrder ? 'Edit Pending Order' : 'Open Position'}</DialogTitle>
        </DialogHeader>

        <div className='space-y-6 py-4'>
          {/* Ticker Selection */}
          <div>
            <label className='text-sm font-medium mb-2 block'>Ticker</label>
            <div className='grid grid-cols-4 gap-2'>
              {SUPPORTED_TICKERS.map((t) => (
                <button
                  key={t}
                  type='button'
                  onClick={() => setTicker(t)}
                  className={`py-2 px-3 rounded-md border-2 font-medium transition-all text-sm ${
                    ticker === t
                      ? 'border-blue-500 bg-blue-500/20 text-blue-400'
                      : 'border-border bg-background hover:bg-muted text-muted-foreground'
                  }`}
                >
                  {t}
                </button>
              ))}
            </div>
          </div>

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

          {/* Entry Price */}
          <div>
            <div className='flex items-center justify-between mb-2'>
              <label className='text-sm font-medium'>Limit Price</label>
              <span className='text-xs text-muted-foreground'>
                Current: ${currentPrice?.toFixed(2) ?? '—'}
              </span>
            </div>
            <div className='flex items-center gap-2'>
              <span className='text-sm'>$</span>
              <input
                type='number'
                step='0.25'
                value={limitPrice}
                onChange={(e) => setLimitPrice(e.target.value)}
                placeholder={currentPrice ? `Current: ${currentPrice.toFixed(2)}` : 'Enter price'}
                className='flex-1 px-3 py-2 bg-background border rounded-md text-sm font-mono'
              />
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
                      {scaleOutTargets
                        ? scaleOutTargets.map((t, i) => (
                          <div key={i} className='font-medium'>
                            {t.quantity}× @ +{t.points.toFixed(1)} pts
                          </div>
                        ))
                        : (
                          <span className='text-muted-foreground'>
                            {hasPrice ? 'None' : 'Enter price first'}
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
                            {hasPrice ? 'None' : 'Enter price first'}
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
                  initialTargets={scaleOutTargets ?? undefined}
                  onSelect={(config) => setScaleOutTargets(config?.targets ?? null)}
                />
                <PriceTargetEditor
                  isOpen={showStopEditor}
                  onClose={() => setShowStopEditor(false)}
                  ticker={ticker}
                  currentPrice={entryPrice}
                  direction={direction}
                  initialMode='stop'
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
