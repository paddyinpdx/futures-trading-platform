import { api } from '@/api/client'
import type { EditableTarget } from '@/api/types'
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
import { formatLevelDisplayName } from '@/lib/utils'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { formatExitReason } from '@/utils/exitReasons'
import { useEffect, useState } from 'react'
import { toast } from 'sonner'

interface PendingOrderValues {
  id: string
  ticker: string
  direction: 'long' | 'short'
  limit_price: number
  stop_price?: number | null
  price_profit_target?: number | null
  trading_account?: string
  quantity?: number
  targets?: EditableTarget[]
}

interface ManualTradeDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  editingOrder?: PendingOrderValues | null
}

// Fallback prices when price feed is not running (e.g., localhost)
const FALLBACK_PRICES: Record<string, number> = { MES: 6900, MNQ: 25000 }

// Tickers selectable for manual trades. Mirrors apps/api/brokers/ibkr/client.py
// SUPPORTED_TICKERS (subset: futures the operator manually trades).
const SUPPORTED_TICKERS = ['MES', 'MNQ'] as const
type SupportedTicker = (typeof SUPPORTED_TICKERS)[number]

export function ManualTradeDialog({ open, onOpenChange, editingOrder }: ManualTradeDialogProps) {
  const { tickerPrices, activeProfileTicker, isMarketOpen } = useSystemStore()
  const [direction, setDirection] = useState<'long' | 'short'>('long')
  const [orderType, setOrderType] = useState<'market' | 'limit'>('limit')
  const [limitPrice, setLimitPrice] = useState<string>('')
  const [quantity, setQuantity] = useState<number>(1)
  const [submitting, setSubmitting] = useState(false)
  const [showConfirmation, setShowConfirmation] = useState(false)

  const defaultTicker: SupportedTicker =
    (SUPPORTED_TICKERS as readonly string[]).includes(activeProfileTicker ?? '')
      ? (activeProfileTicker as SupportedTicker)
      : 'MNQ'
  const [selectedTicker, setSelectedTicker] = useState<SupportedTicker>(defaultTicker)
  const ticker = selectedTicker
  // Exit settings
  const [profitTargets, setProfitTargets] = useState<EditableTarget[] | null>(null)
  const [stopLossPrice, setStopLossPrice] = useState<number | null>(null)
  const [stopLossLevelKey, setStopLossLevelKey] = useState<string | null>(null)
  const [showTargetEditor, setShowTargetEditor] = useState(false)
  const [showStopEditor, setShowStopEditor] = useState(false)

  // Get current price for selected ticker (with fallback for no price feed)
  const currentPrice = tickerPrices?.[ticker]?.current || FALLBACK_PRICES[ticker] || null

  // Fetch profile defaults and pre-populate price when dialog opens
  useEffect(() => {
    if (open && !editingOrder) {
      api.getActiveProfile().then((profile) => {
        const profileQty = profile.settings?.position?.quantity || 1
        const mgmt = profile.settings?.management
        // Default to the contracts the active profile allows for the current
        // session — RTH vs overnight cap — minus what's already open across all
        // tickers (the margin cap is account-level), so the pre-filled qty can't
        // be margin-rejected on submit. 2026-06-22: the modal offered 2 while the
        // overnight cap was 1, so every submit 400'd. isMarketOpen() ≈ RTH, the
        // same regular-hours check the server's margin gate uses.
        const sessionCap = isMarketOpen()
          ? (mgmt?.max_open_contracts_rth ?? profileQty)
          : (mgmt?.max_open_contracts_overnight ?? profileQty)
        const alreadyOpen = usePositionsStore.getState().openPositions.reduce(
          (sum, p) => sum + (p.remaining_quantity ?? p.initial_quantity ?? 0),
          0,
        )
        const available = Math.max(0, sessionCap - alreadyOpen)
        // Clamp to [1, min(per-trade size, remaining slots)]. When the account is
        // already at the cap (available 0) this floors to 1 — the operator still
        // sees a submittable field; the server margin gate makes the final call.
        setQuantity(Math.max(1, Math.min(profileQty, available)))
      }).catch(() => {})
      // Pre-populate limit price from current price (already includes fallback)
      if (currentPrice && currentPrice > 0) {
        setLimitPrice(currentPrice.toFixed(2))
      }
    }
  }, [open]) // eslint-disable-line react-hooks/exhaustive-deps

  // Keep price synced with market when in market mode
  useEffect(() => {
    if (orderType === 'market' && currentPrice && currentPrice > 0) {
      setLimitPrice(currentPrice.toFixed(2))
    }
  }, [orderType, currentPrice])

  // Pre-populate form when editing a pending order
  useEffect(() => {
    if (editingOrder && open) {
      setDirection(editingOrder.direction)
      setLimitPrice(editingOrder.limit_price.toString())
      setStopLossPrice(editingOrder.stop_price ?? null)
      setQuantity(editingOrder.quantity ?? 1)
      setProfitTargets(
        editingOrder.targets && editingOrder.targets.length > 0
          ? editingOrder.targets
          : null,
      )
      if ((SUPPORTED_TICKERS as readonly string[]).includes(editingOrder.ticker)) {
        setSelectedTicker(editingOrder.ticker as SupportedTicker)
      }
    }
  }, [editingOrder, open])

  // Targets/stop/limit price were resolved against the prior ticker's levels.
  // Switching tickers invalidates them: reseed limitPrice from the new ticker's
  // market and clear the level-bound exits so the user re-picks.
  const handleTickerChange = (next: SupportedTicker) => {
    if (next === selectedTicker) return
    setSelectedTicker(next)
    setProfitTargets(null)
    setStopLossPrice(null)
    setStopLossLevelKey(null)
    const nextPrice = tickerPrices?.[next]?.current || FALLBACK_PRICES[next] || null
    setLimitPrice(nextPrice && nextPrice > 0 ? nextPrice.toFixed(2) : '')
  }

  const handleInitialSubmit = () => {
    if (orderType === 'limit') {
      if (!limitPrice) {
        toast.error('Please enter a limit price')
        return
      }
      const price = parseFloat(limitPrice)
      if (isNaN(price) || price <= 0) {
        toast.error('Invalid limit price')
        return
      }
    } else if (!currentPrice || currentPrice <= 0) {
      toast.error('No market price available')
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
        await api.updatePendingOrder(editingOrder.id, {
          direction,
          limit_price: price,
          price_stop_loss: stopLossPrice,
          quantity,
          targets: profitTargets
            ? profitTargets.map((t) => ({
              points: t.points,
              quantity: t.quantity,
              level: t.level,
            }))
            : undefined,
        })
        toast.success('Pending order updated')
        await usePositionsStore.getState().fetchAll()
      } else {
        // Create new trade
        await api.openManualTrade({
          ticker,
          direction,
          price,
          quantity,
          order_type: orderType,
          targets: profitTargets ?? undefined,
          price_stop_loss: stopLossPrice ?? undefined,
          stop_level: stopLossLevelKey ?? undefined,
        })
        toast.success(
          orderType === 'market'
            ? `${direction === 'long' ? 'Long' : 'Short'} market order opened on ${ticker}`
            : `${direction === 'long' ? 'Long' : 'Short'} limit order placed on ${ticker} at $${
              price.toFixed(2)
            }`,
        )
      }
      onOpenChange(false)
      setShowConfirmation(false)
      // Reset form
      setDirection('long')
      setOrderType('limit')
      setQuantity(1)
      setProfitTargets(null)
      setStopLossPrice(null)
      setStopLossLevelKey(null)
      setLimitPrice('')
      setSelectedTicker(defaultTicker)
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
      setOrderType('limit')
      setLimitPrice('')
      setQuantity(1)
      setProfitTargets(null)
      setStopLossPrice(null)
      setSelectedTicker(defaultTicker)
    }
    onOpenChange(open)
  }

  if (showConfirmation) {
    return (
      <Dialog open={open} onOpenChange={handleDialogClose}>
        <DialogContent className='min-w-[480px]'>
          <DialogHeader>
            <DialogTitle>{editingOrder ? 'Confirm Changes' : 'Confirm Trade'}</DialogTitle>
            <DialogDescription>
              {orderType === 'market' ? 'Market' : 'Limit'}{' '}
              {direction === 'long' ? 'Long' : 'Short'} {quantity}× {ticker}{' '}
              {orderType === 'market' ? '@ market' : `at $${parseFloat(limitPrice).toFixed(2)}`}
              {' '}
              — are you sure?
            </DialogDescription>
          </DialogHeader>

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
          <div className='flex items-center justify-between'>
            <DialogTitle>
              {editingOrder ? 'Edit Pending Order' : `Open ${ticker} Position`}
            </DialogTitle>
            {currentPrice && (
              <span className='text-sm text-muted-foreground'>
                Current Price:{' '}
                <span className='font-semibold text-foreground'>${currentPrice.toFixed(2)}</span>
              </span>
            )}
          </div>
        </DialogHeader>

        <div className='space-y-6 py-4'>
          <div>
            <label className='text-sm font-medium mb-2 block'>Ticker</label>
            <div className='grid grid-cols-2 gap-2'>
              {SUPPORTED_TICKERS.map((t) => (
                <button
                  key={t}
                  type='button'
                  onClick={() => handleTickerChange(t)}
                  disabled={!!editingOrder}
                  className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                    selectedTicker === t
                      ? 'border-blue-500 bg-blue-500/10 text-blue-500'
                      : 'border-border bg-background hover:bg-muted'
                  } ${editingOrder ? 'opacity-60 cursor-not-allowed' : ''}`}
                >
                  {t}
                </button>
              ))}
            </div>
          </div>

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

          {/* Quantity, Order Type, Price */}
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
              <label className='text-sm font-medium mb-2 block'>Order Type</label>
              <div className='grid grid-cols-2 gap-1'>
                <button
                  type='button'
                  onClick={() => setOrderType('limit')}
                  className={`px-3 py-2 rounded-md border text-sm font-medium transition-all ${
                    orderType === 'limit'
                      ? 'border-blue-500 bg-blue-500/10 text-blue-500'
                      : 'border-border bg-background hover:bg-muted'
                  }`}
                >
                  Limit
                </button>
                <button
                  type='button'
                  onClick={() => setOrderType('market')}
                  className={`px-3 py-2 rounded-md border text-sm font-medium transition-all ${
                    orderType === 'market'
                      ? 'border-yellow-500 bg-yellow-500/10 text-yellow-500'
                      : 'border-border bg-background hover:bg-muted'
                  }`}
                >
                  Market
                </button>
              </div>
            </div>
            <div>
              <label className='text-sm font-medium mb-2 block ml-[17px]'>
                {orderType === 'limit' ? 'Limit Price' : 'Market Price'}
              </label>
              <div className='flex items-center gap-2'>
                <span className='text-sm'>$</span>
                <input
                  type='number'
                  step='0.25'
                  value={limitPrice}
                  onChange={(e) => setLimitPrice(e.target.value)}
                  disabled={orderType === 'market'}
                  placeholder={currentPrice ? `${currentPrice.toFixed(2)}` : 'Price'}
                  className={`w-28 px-3 py-2 border rounded-md text-sm font-mono ${
                    orderType === 'market'
                      ? 'bg-muted text-muted-foreground cursor-not-allowed'
                      : 'bg-background'
                  }`}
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
                    <div className='space-y-0.5 ml-2'>
                      {profitTargets
                        ? profitTargets.map((t, i) => (
                          <div key={i}>
                            <div className='flex items-center gap-2 text-xs'>
                              <span className='text-muted-foreground w-6'>{t.quantity}×</span>
                              {t.price
                                ? <span className='font-medium'>${t.price.toFixed(2)}</span>
                                : null}
                              <span className='text-muted-foreground'>
                                ({t.points.toFixed(1)} pts)
                              </span>
                            </div>
                            {t.level && t.level !== 'custom' && t.level !== 'remainder'
                              ? (
                                <div className='text-xs ml-8'>
                                  <span className='text-green-600'>
                                    {t.displayName || formatExitReason(`tp:${t.level}`)}
                                  </span>
                                </div>
                              )
                              : t.level === 'remainder'
                              ? (
                                <div className='text-xs ml-8'>
                                  <span className='text-muted-foreground'>Remainder</span>
                                </div>
                              )
                              : null}
                          </div>
                        ))
                        : (
                          <span className='text-xs text-muted-foreground'>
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
                    <div className='text-xs text-right'>
                      {stopLossPrice
                        ? (
                          <>
                            <span className='font-medium'>${stopLossPrice.toFixed(2)}</span>
                            {stopLossLevelKey && (
                              <div className='text-green-600'>
                                {formatLevelDisplayName(stopLossLevelKey)}
                              </div>
                            )}
                          </>
                        )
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
                  onSelect={(config) => {
                    setStopLossPrice(config?.stopPrice ?? null)
                    setStopLossLevelKey(config?.stopLevel ?? null)
                  }}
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
            disabled={(orderType === 'limit' && !limitPrice) || submitting}
            className='bg-green-600 hover:bg-green-700 text-white'
          >
            Confirm
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
