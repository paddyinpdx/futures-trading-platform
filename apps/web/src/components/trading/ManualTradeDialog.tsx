import { api } from '@/api/client'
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
  price_breakeven?: number | null
  trading_account?: string
}

interface ManualTradeDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  editingOrder?: PendingOrderValues | null
}

const SUPPORTED_TICKERS = ['MES1', 'MNQ1', 'SPY', 'QQQ'] as const
type SupportedTicker = typeof SUPPORTED_TICKERS[number]

interface Account {
  name: string
  type: string
  default_ticker: string
  enabled: boolean
  is_demo: boolean
  can_place_orders: boolean
}

export function ManualTradeDialog({ open, onOpenChange, editingOrder }: ManualTradeDialogProps) {
  const { tickerPrices } = useSystemStore()
  const [direction, setDirection] = useState<'long' | 'short'>('long')
  const [limitPrice, setLimitPrice] = useState<string>('')
  const [submitting, setSubmitting] = useState(false)
  const [showConfirmation, setShowConfirmation] = useState(false)

  // Ticker and account
  const [ticker, setTicker] = useState<SupportedTicker>('MES1')
  const [account, setAccount] = useState<string>('')
  const [accounts, setAccounts] = useState<Account[]>([])
  const [loadingAccounts, setLoadingAccounts] = useState(false)

  // Price management
  const [priceProfitTarget, setPriceProfitTarget] = useState<string>('')
  const [priceStopLoss, setPriceStopLoss] = useState<string>('')
  const [priceBreakeven, setPriceBreakeven] = useState<string>('')

  // Get current price for selected ticker
  const currentPrice = tickerPrices?.[ticker]?.current || null

  // Fetch accounts when dialog opens
  useEffect(() => {
    const fetchAccounts = async () => {
      if (!open) return

      setLoadingAccounts(true)
      try {
        const data = await api.getAccounts()
        setAccounts(data.accounts)
        setAccount(data.active_account)
      } catch (error) {
        console.error('Failed to fetch accounts:', error)
        toast.error('Failed to load accounts')
      } finally {
        setLoadingAccounts(false)
      }
    }

    fetchAccounts()
  }, [open])

  // Pre-populate form when editing a pending order
  useEffect(() => {
    if (editingOrder && open) {
      setDirection(editingOrder.direction)
      if (SUPPORTED_TICKERS.includes(editingOrder.ticker as SupportedTicker)) {
        setTicker(editingOrder.ticker as SupportedTicker)
      }
      setLimitPrice(editingOrder.limit_price.toString())
      setPriceStopLoss(editingOrder.price_stop_loss?.toString() || '')
      setPriceProfitTarget(editingOrder.price_profit_target?.toString() || '')
      setPriceBreakeven(editingOrder.price_breakeven?.toString() || '')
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

    // Validate price inputs
    const stopVal = priceStopLoss ? parseFloat(priceStopLoss) : null
    const targetVal = priceProfitTarget ? parseFloat(priceProfitTarget) : null

    if (stopVal) {
      if (direction === 'long') {
        if (stopVal >= price) {
          toast.error('For long positions, stop must be below entry price')
          return
        }
        if (targetVal && targetVal <= price) {
          toast.error('For long positions, target must be above entry price')
          return
        }
      } else {
        if (stopVal <= price) {
          toast.error('For short positions, stop must be above entry price')
          return
        }
        if (targetVal && targetVal >= price) {
          toast.error('For short positions, target must be below entry price')
          return
        }
      }
    }

    setSubmitting(true)
    try {
      if (editingOrder) {
        // Update existing pending order
        await api.updatePendingOrder(editingOrder.id, {
          direction,
          limit_price: price,
          price_profit_target: targetVal,
          price_stop_loss: stopVal,
          price_breakeven: priceBreakeven ? parseFloat(priceBreakeven) : null,
        })
        toast.success('Pending order updated')
      } else {
        // Create new trade
        await api.openManualTrade({
          ticker,
          account,
          direction,
          price,
          entry_price_mode: 'price_level',
          target_mode: 'price_level',
          price_profit_target: targetVal || undefined,
          price_stop_loss: stopVal || undefined,
          breakeven_mode: 'price_level',
          price_breakeven: priceBreakeven ? parseFloat(priceBreakeven) : undefined,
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
      setTicker('MES1')
      setPriceProfitTarget('')
      setPriceStopLoss('')
      setPriceBreakeven('')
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
      setPriceProfitTarget('')
      setPriceStopLoss('')
      setPriceBreakeven('')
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
                  <span className='text-muted-foreground'>Account</span>
                  <span className='font-medium'>{account}</span>
                </div>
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
                {priceStopLoss && (
                  <div className='flex justify-between'>
                    <span className='text-muted-foreground'>Stop Loss</span>
                    <span className='font-mono font-medium text-red-500'>
                      ${parseFloat(priceStopLoss).toFixed(2)}
                    </span>
                  </div>
                )}
                {priceProfitTarget && (
                  <div className='flex justify-between'>
                    <span className='text-muted-foreground'>Profit Target</span>
                    <span className='font-mono font-medium text-green-500'>
                      ${parseFloat(priceProfitTarget).toFixed(2)}
                    </span>
                  </div>
                )}
                {priceBreakeven && (
                  <div className='flex justify-between'>
                    <span className='text-muted-foreground'>Breakeven</span>
                    <span className='font-mono font-medium text-blue-500'>
                      ${parseFloat(priceBreakeven).toFixed(2)}
                    </span>
                  </div>
                )}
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
          <DialogTitle>{editingOrder ? 'Edit Pending Order' : 'Open Manual Trade'}</DialogTitle>
          <div className='flex items-center gap-2 mt-1'>
            <span className='text-xs px-2 py-0.5 rounded-full border bg-muted'>
              {ticker}: ${currentPrice?.toFixed(2) ?? '—'}
            </span>
          </div>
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
                      ? 'border-primary bg-primary/10 text-primary'
                      : 'border-border bg-background hover:bg-muted'
                  }`}
                >
                  {t}
                </button>
              ))}
            </div>
            <div className='text-xs text-muted-foreground mt-1'>
              {ticker.startsWith('M') ? 'Micro E-mini Future' : 'ETF'}
            </div>
          </div>

          {/* Account Selection */}
          <div>
            <label className='text-sm font-medium mb-2 block'>Account</label>
            <select
              value={account}
              onChange={(e) => setAccount(e.target.value)}
              className='w-full px-3 py-2 bg-background border rounded-md text-sm'
              disabled={loadingAccounts}
            >
              {accounts.map((acc) => (
                <option key={acc.name} value={acc.name}>
                  {acc.name} ({acc.type}) - Default: {acc.default_ticker}
                  {acc.is_demo ? ' [DEMO]' : ''}
                </option>
              ))}
            </select>
            {accounts.find((a) => a.name === account)?.is_demo && (
              <div className='text-xs text-yellow-600 mt-1'>
                Demo account: uses real pricing but NEVER places real orders
              </div>
            )}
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
                Long (Bullish)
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
                Short (Bearish)
              </button>
            </div>
          </div>

          {/* Entry Price */}
          <div>
            <label className='text-sm font-medium mb-2 block'>Limit Price</label>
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
            <div className='text-xs text-muted-foreground mt-1'>
              Order will be placed as a limit order at this price
            </div>
          </div>

          {/* Price Management */}
          <div className='space-y-4 border-t pt-4'>
            <div className='text-sm font-medium'>Exit Settings</div>

            {/* Stop Loss */}
            <div>
              <label className='text-sm text-muted-foreground mb-1 block'>
                Stop Loss <span className='text-xs'>(optional)</span>
              </label>
              <div className='flex items-center gap-2'>
                <span className='text-sm'>$</span>
                <input
                  type='number'
                  step='0.25'
                  value={priceStopLoss}
                  onChange={(e) => setPriceStopLoss(e.target.value)}
                  placeholder={direction === 'long'
                    ? 'Below entry (e.g., entry - 10)'
                    : 'Above entry (e.g., entry + 10)'}
                  className='flex-1 px-3 py-2 border rounded font-mono text-sm'
                />
              </div>
            </div>

            {/* Profit Target */}
            <div>
              <label className='text-sm text-muted-foreground mb-1 block'>
                Profit Target <span className='text-xs'>(optional)</span>
              </label>
              <div className='flex items-center gap-2'>
                <span className='text-sm'>$</span>
                <input
                  type='number'
                  step='0.25'
                  value={priceProfitTarget}
                  onChange={(e) => setPriceProfitTarget(e.target.value)}
                  placeholder={direction === 'long'
                    ? 'Above entry (e.g., entry + 25)'
                    : 'Below entry (e.g., entry - 25)'}
                  className='flex-1 px-3 py-2 border rounded font-mono text-sm'
                />
              </div>
            </div>

            {/* Breakeven */}
            <div>
              <label className='text-sm text-muted-foreground mb-1 block'>
                Breakeven Trigger <span className='text-xs'>(optional)</span>
              </label>
              <div className='flex items-center gap-2'>
                <span className='text-sm'>$</span>
                <input
                  type='number'
                  step='0.25'
                  value={priceBreakeven}
                  onChange={(e) => setPriceBreakeven(e.target.value)}
                  placeholder='Move stop to entry when price reaches this level'
                  className='flex-1 px-3 py-2 border rounded font-mono text-sm'
                />
              </div>
            </div>

            {/* Quick Presets */}
            {limitPrice && (
              <div>
                <label className='text-xs text-muted-foreground mb-2 block'>Quick Set:</label>
                <div className='grid grid-cols-3 gap-2'>
                  <button
                    type='button'
                    onClick={() => {
                      const price = parseFloat(limitPrice)
                      if (price) {
                        const dir = direction === 'long' ? 1 : -1
                        setPriceProfitTarget((price + (25 * dir)).toFixed(2))
                        setPriceStopLoss((price - (15 * dir)).toFixed(2))
                      }
                    }}
                    className='px-2 py-1 text-xs border rounded hover:bg-muted'
                  >
                    +25 / -15
                  </button>
                  <button
                    type='button'
                    onClick={() => {
                      const price = parseFloat(limitPrice)
                      if (price) {
                        const dir = direction === 'long' ? 1 : -1
                        setPriceProfitTarget((price + (50 * dir)).toFixed(2))
                        setPriceStopLoss((price - (25 * dir)).toFixed(2))
                      }
                    }}
                    className='px-2 py-1 text-xs border rounded hover:bg-muted'
                  >
                    +50 / -25
                  </button>
                  <button
                    type='button'
                    onClick={() => {
                      const price = parseFloat(limitPrice)
                      if (price) {
                        const dir = direction === 'long' ? 1 : -1
                        setPriceProfitTarget('')
                        setPriceStopLoss((price - (30 * dir)).toFixed(2))
                      }
                    }}
                    className='px-2 py-1 text-xs border rounded hover:bg-muted'
                  >
                    Runner -30
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* Trade Summary */}
          <div className='bg-muted rounded-md p-4 space-y-2 text-sm'>
            <div className='flex justify-between'>
              <span className='text-muted-foreground'>Ticker</span>
              <span className='font-medium'>{ticker}</span>
            </div>
            <div className='flex justify-between'>
              <span className='text-muted-foreground'>Current Price</span>
              <span className='font-medium'>${currentPrice?.toFixed(2) ?? '—'}</span>
            </div>
            <div className='flex justify-between'>
              <span className='text-muted-foreground'>Direction</span>
              <span
                className={`font-medium ${
                  direction === 'long' ? 'text-green-500' : 'text-red-500'
                }`}
              >
                {direction === 'long' ? 'Long' : 'Short'}
              </span>
            </div>
          </div>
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
