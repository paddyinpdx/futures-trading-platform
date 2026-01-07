import { useState, useEffect } from 'react'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { useSystemStore } from '@/stores/useSystemStore'
import { api } from '@/api/client'
import { toast } from 'sonner'

interface OptionQuote {
  strike: number
  offset: number
  bid: number
  ask: number
  mark: number
  last: number
  delta: number
  symbol: string
}

interface PendingOrderValues {
  id: string
  ticker: string
  direction: 'bullish' | 'bearish'
  limit_price: number
  spx_stop_loss?: number | null
  spx_profit_target?: number | null
  spx_breakeven_price?: number | null
  trading_account?: string
}

interface ManualTradeDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  editingOrder?: PendingOrderValues | null
}

export function ManualTradeDialog({ open, onOpenChange, editingOrder }: ManualTradeDialogProps) {
  const { currentPrice } = useSystemStore()
  const [direction, setDirection] = useState<'bullish' | 'bearish'>('bullish')
  const [limitPrice, setLimitPrice] = useState<string>('')
  const [submitting, setSubmitting] = useState(false)
  const [showConfirmation, setShowConfirmation] = useState(false)
  const [quotes, setQuotes] = useState<OptionQuote[]>([])
  const [loadingQuotes, setLoadingQuotes] = useState(false)
  const [lastFetchedPrice, setLastFetchedPrice] = useState<number | null>(null)
  const [quoteError, setQuoteError] = useState<string | null>(null)
  const [quoteLoadStartTime, setQuoteLoadStartTime] = useState<number | null>(null)

  // Multi-account and ticker support
  const [ticker, setTicker] = useState<'SPX' | 'SPY'>('SPX')
  const [account, setAccount] = useState<string>('')
  const [accounts, setAccounts] = useState<any[]>([])
  const [loadingAccounts, setLoadingAccounts] = useState(false)

  // SPX price management
  const [targetMode, setTargetMode] = useState<'spx_price' | 'option_pct'>('spx_price')
  const [spxProfitTarget, setSpxProfitTarget] = useState<string>('')
  const [spxStopLoss, setSpxStopLoss] = useState<string>('')
  const [breakevenMode, setBreakevenMode] = useState<'option_pct' | 'spx_price'>('option_pct')
  const [spxBreakevenPrice, setSpxBreakevenPrice] = useState<string>('')

  // Entry price mode: 'option' (enter option limit price) or 'spx' (enter SPX price)
  const [entryPriceMode, setEntryPriceMode] = useState<'option' | 'spx'>('option')
  const [customSpxPrice, setCustomSpxPrice] = useState<string>('')

  // Get the effective SPX price for fetching quotes
  const effectivePrice = entryPriceMode === 'spx' && customSpxPrice
    ? parseFloat(customSpxPrice)
    : currentPrice

  // Fetch accounts when dialog opens
  useEffect(() => {
    const fetchAccounts = async () => {
      if (!open) return

      setLoadingAccounts(true)
      try {
        const data = await api.getAccounts()
        setAccounts(data.accounts)
        setAccount(data.active_account) // Default to active account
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
      setTicker(editingOrder.ticker as 'SPX' | 'SPY')
      setEntryPriceMode('spx')
      setCustomSpxPrice(editingOrder.limit_price.toString())
      setTargetMode('spx_price')
      setSpxStopLoss(editingOrder.spx_stop_loss?.toString() || '')
      setSpxProfitTarget(editingOrder.spx_profit_target?.toString() || '')
      setSpxBreakevenPrice(editingOrder.spx_breakeven_price?.toString() || '')
      if (editingOrder.trading_account) {
        setAccount(editingOrder.trading_account)
      }
    }
  }, [editingOrder, open])

  const handleInitialSubmit = () => {
    if (!effectivePrice) {
      toast.error(entryPriceMode === 'spx' ? 'Please enter an SPX price' : 'Current price not available')
      return
    }

    if (entryPriceMode === 'option' && !limitPrice) {
      toast.error('Please enter an option limit price')
      return
    }

    // Log the API request details
    const requestData = {
      ticker,
      account,
      direction,
      price: effectivePrice,
      optionType: direction === 'bullish' ? 'CALL' : 'PUT',
      dte: 0,
    }

    console.log('=== Trade Request Preview ===')
    console.log('Trade Parameters:', requestData)
    console.log('Endpoint: POST /trades/manual')
    console.log(`Will fetch ATM strike for ${ticker} at $${effectivePrice.toFixed(2)}${entryPriceMode === 'spx' ? ' (SPX PRICE MODE)' : ''}`)
    console.log('Option Type:', requestData.optionType)
    console.log('Account:', account)
    console.log('Expiration: DTE0 (same day)')
    console.log('Entry Mode:', entryPriceMode === 'spx' ? 'SPX Price' : 'Option Limit Price')
    if (entryPriceMode === 'option') {
      console.log('Option Limit Price: $' + limitPrice)
    }
    console.log('================================')

    setShowConfirmation(true)
  }

  const handleFinalConfirm = async () => {
    if (!effectivePrice) return

    // Validate SPX inputs if in spx_price mode
    if (targetMode === 'spx_price') {
      if (!spxStopLoss) {
        toast.error('Stop loss required for SPX price mode')
        return
      }

      const stopVal = parseFloat(spxStopLoss)
      const targetVal = spxProfitTarget ? parseFloat(spxProfitTarget) : null

      if (direction === 'bullish') {
        if (stopVal >= effectivePrice) {
          toast.error('For calls, stop must be below entry price')
          return
        }
        if (targetVal && targetVal <= effectivePrice) {
          toast.error('For calls, target must be above entry price')
          return
        }
      } else {
        if (stopVal <= effectivePrice) {
          toast.error('For puts, stop must be above entry price')
          return
        }
        if (targetVal && targetVal >= effectivePrice) {
          toast.error('For puts, target must be below entry price')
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
          limit_price: effectivePrice,
          spx_profit_target: spxProfitTarget ? parseFloat(spxProfitTarget) : null,
          spx_stop_loss: spxStopLoss ? parseFloat(spxStopLoss) : null,
          spx_breakeven_price: spxBreakevenPrice ? parseFloat(spxBreakevenPrice) : null,
        })
        toast.success(`Pending order updated`)
      } else {
        // Create new trade
        await api.openManualTrade({
          ticker,
          account,
          direction,
          price: effectivePrice,
          entry_price_mode: entryPriceMode,
          target_mode: targetMode,
          spx_profit_target: spxProfitTarget ? parseFloat(spxProfitTarget) : undefined,
          spx_stop_loss: spxStopLoss ? parseFloat(spxStopLoss) : undefined,
          breakeven_mode: breakevenMode,
          spx_breakeven_price: spxBreakevenPrice ? parseFloat(spxBreakevenPrice) : undefined,
        })
        toast.success(
          `${direction === 'bullish' ? 'Call' : 'Put'} trade opened on ${ticker} via ${account} at SPX $${effectivePrice.toFixed(2)}${entryPriceMode === 'spx' ? ' (custom)' : ''}`
        )
      }
      onOpenChange(false)
      setShowConfirmation(false)
      // Reset form (keep account - it comes from API)
      setDirection('bullish')
      setTicker('SPX')
      setTargetMode('spx_price')
      setSpxProfitTarget('')
      setSpxStopLoss('')
      setBreakevenMode('option_pct')
      setSpxBreakevenPrice('')
      setEntryPriceMode('option')
      setCustomSpxPrice('')
      setLimitPrice('')
    } catch (error) {
      console.error(editingOrder ? 'Failed to update pending order:' : 'Failed to open manual trade:', error)
      toast.error(editingOrder ? 'Failed to update order' : 'Failed to open trade')
    } finally {
      setSubmitting(false)
    }
  }

  const handleDialogClose = (open: boolean) => {
    if (!open) {
      setShowConfirmation(false)
      setQuotes([])
      setLimitPrice('')
      setLastFetchedPrice(null)
      setEntryPriceMode('option')
      setCustomSpxPrice('')
      setQuoteError(null)
      setQuoteLoadStartTime(null)
    }
    onOpenChange(open)
  }

  // Fetch option quotes when dialog opens or when price/direction changes
  useEffect(() => {
    const fetchQuotes = async () => {
      if (!open || !effectivePrice) return

      // Only fetch if price changed significantly or direction changed
      if (lastFetchedPrice && Math.abs(effectivePrice - lastFetchedPrice) < 1) {
        return
      }

      // Set start time if not already set
      if (!quoteLoadStartTime) {
        setQuoteLoadStartTime(Date.now())
      }

      setLoadingQuotes(true)
      setQuoteError(null)

      try {
        const data = await api.getOptionQuotes('SPX', effectivePrice, direction)
        if (data.error) {
          console.error('Quote API error:', data.error)

          // Check if 20 seconds have passed since we started loading
          const timeElapsed = Date.now() - (quoteLoadStartTime || Date.now())
          if (timeElapsed > 20000) {
            setQuoteError('Failed to load quotes: ' + data.error)
          }
        } else if (data.strikes) {
          setQuotes(data.strikes)
          setLastFetchedPrice(effectivePrice)
          setQuoteError(null)
          setQuoteLoadStartTime(null)

          // Auto-set limit price to ATM mark if not set
          if (!limitPrice) {
            const atmQuote = data.strikes.find((q: OptionQuote) => q.offset === 0)
            if (atmQuote && atmQuote.mark > 0) {
              setLimitPrice(atmQuote.mark.toFixed(2))
            }
          }
        }
      } catch (error) {
        console.error('Failed to fetch option quotes:', error)

        // Check if 20 seconds have passed since we started loading
        const timeElapsed = Date.now() - (quoteLoadStartTime || Date.now())
        if (timeElapsed > 20000) {
          setQuoteError('Failed to load option quotes. Check Schwab authentication.')
        }
      } finally {
        setLoadingQuotes(false)
      }
    }

    fetchQuotes()
  }, [open, effectivePrice, direction])

  // Refresh quotes every 10 seconds while dialog is open
  useEffect(() => {
    if (!open) return

    const interval = setInterval(async () => {
      if (!effectivePrice) return

      try {
        const data = await api.getOptionQuotes('SPX', effectivePrice, direction)
        if (data.strikes) {
          setQuotes(data.strikes)
        }
      } catch (error) {
        console.error('Failed to refresh quotes:', error)
      }
    }, 10000)

    return () => clearInterval(interval)
  }, [open, effectivePrice, direction])

  if (showConfirmation) {
    return (
      <Dialog open={open} onOpenChange={handleDialogClose}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{editingOrder ? 'Confirm Changes' : 'Confirm Trade'}</DialogTitle>
            <DialogDescription>
              {editingOrder ? 'Review your changes before saving' : 'Review your order before submitting to Schwab'}
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 py-4">
            <div className="bg-yellow-500/10 border border-yellow-500/30 rounded-md p-4">
              <div className="text-sm font-semibold text-yellow-600 mb-2">⚠️ Order Preview</div>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Account</span>
                  <span className="font-medium">{account}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Ticker</span>
                  <span className="font-mono font-medium">{ticker}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Option Type</span>
                  <span className={`font-medium ${direction === 'bullish' ? 'text-green-500' : 'text-red-500'}`}>
                    {direction === 'bullish' ? 'CALL' : 'PUT'}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Expiration</span>
                  <span className="font-medium">DTE0 (Today)</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Entry Mode</span>
                  <span className={`font-medium ${entryPriceMode === 'spx' ? 'text-blue-500' : ''}`}>
                    {entryPriceMode === 'spx' ? 'SPX Price' : 'Option Price'}
                  </span>
                </div>
                {entryPriceMode === 'spx' ? (
                  <div className="flex justify-between">
                    <span className="text-muted-foreground">SPX Entry Price</span>
                    <span className="font-mono font-medium text-blue-500">${effectivePrice?.toFixed(2)}</span>
                  </div>
                ) : (
                  <>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">Current SPX Price</span>
                      <span className="font-mono font-medium">${currentPrice?.toFixed(2)}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">Option Limit Price</span>
                      <span className="font-mono font-medium">${limitPrice || 'Market'}</span>
                    </div>
                  </>
                )}
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Strike Selection</span>
                  <span className="font-medium">ATM (Auto)</span>
                </div>
                {targetMode === 'spx_price' && (
                  <>
                    <div className="border-t border-yellow-500/20 mt-2 pt-2"></div>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground font-semibold">Management Mode</span>
                      <span className="font-medium">SPX Price Levels</span>
                    </div>
                    {spxStopLoss && (
                      <div className="flex justify-between">
                        <span className="text-muted-foreground">Stop Loss</span>
                        <span className="font-mono font-medium text-red-500">${parseFloat(spxStopLoss).toFixed(2)}</span>
                      </div>
                    )}
                    {spxProfitTarget && (
                      <div className="flex justify-between">
                        <span className="text-muted-foreground">Profit Target</span>
                        <span className="font-mono font-medium text-green-500">${parseFloat(spxProfitTarget).toFixed(2)}</span>
                      </div>
                    )}
                  </>
                )}
              </div>
            </div>

            <div className="text-xs text-muted-foreground">
              Check the browser console for full API request details.
            </div>
          </div>

          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setShowConfirmation(false)}
              disabled={submitting}
            >
              Back
            </Button>
            <Button
              onClick={handleFinalConfirm}
              disabled={!currentPrice || submitting}
              className="bg-green-600 hover:bg-green-700 text-white"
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
          <div className="flex items-center gap-2 mt-1">
            <span className={`text-xs px-2 py-0.5 rounded-full border ${
              entryPriceMode === 'spx' ? 'bg-blue-500/10 border-blue-500/30 text-blue-600' : 'bg-muted'
            }`}>
              SPX: ${effectivePrice?.toFixed(2) ?? '—'}
              {entryPriceMode === 'spx' && <span className="ml-1 font-semibold">(CUSTOM)</span>}
            </span>
            <span className="text-xs text-muted-foreground">DTE0</span>
          </div>
        </DialogHeader>

        <div className="space-y-6 py-4">
          {/* Ticker Selection */}
          <div>
            <label className="text-sm font-medium mb-2 block">Ticker</label>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setTicker('SPX')}
                className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                  ticker === 'SPX'
                    ? 'border-primary bg-primary/10 text-primary'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                SPX (Index)
              </button>
              <button
                type="button"
                onClick={() => setTicker('SPY')}
                className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                  ticker === 'SPY'
                    ? 'border-primary bg-primary/10 text-primary'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                SPY (ETF)
              </button>
            </div>
          </div>

          {/* Account Selection */}
          <div>
            <label className="text-sm font-medium mb-2 block">Account</label>
            <select
              value={account}
              onChange={(e) => setAccount(e.target.value)}
              className="w-full px-3 py-2 bg-background border rounded-md text-sm"
              disabled={loadingAccounts}
            >
              {accounts.map((acc) => (
                <option key={acc.name} value={acc.name}>
                  {acc.name} ({acc.type}) - Default: {acc.default_ticker}
                  {acc.is_demo ? ' [DEMO - No Real Orders]' : ''}
                </option>
              ))}
            </select>
            {accounts.find((a) => a.name === account)?.is_demo && (
              <div className="text-xs text-yellow-600 mt-1">
                ⚠️ Demo account: uses real pricing but NEVER places real orders
              </div>
            )}
          </div>

          {/* Direction Selection */}
          <div>
            <label className="text-sm font-medium mb-2 block">Direction</label>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setDirection('bullish')}
                className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                  direction === 'bullish'
                    ? 'border-green-500 bg-green-500/10 text-green-500'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                Call (Bullish)
              </button>
              <button
                type="button"
                onClick={() => setDirection('bearish')}
                className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                  direction === 'bearish'
                    ? 'border-red-500 bg-red-500/10 text-red-500'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                Put (Bearish)
              </button>
            </div>
          </div>

          {/* Option Quotes Table */}
          <div>
            <label className="text-sm font-medium mb-2 block">
              Option Prices
            </label>
            {quoteError ? (
              <div className="border border-red-500/30 bg-red-500/10 rounded-md p-6 text-center">
                <div className="text-red-600 font-medium mb-2">⚠️ Failed to Load Quotes</div>
                <div className="text-sm text-red-600/80">{quoteError}</div>
                <div className="text-xs text-muted-foreground mt-2">
                  Check Schwab authentication or try again later
                </div>
              </div>
            ) : loadingQuotes && quotes.length === 0 ? (
              <div className="border rounded-md p-8 text-center bg-muted/30">
                <div className="flex flex-col items-center gap-3">
                  <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-primary"></div>
                  <div className="text-sm text-muted-foreground">
                    Loading option quotes from Schwab...
                  </div>
                  <div className="text-xs text-muted-foreground">
                    This usually takes a few seconds
                  </div>
                </div>
              </div>
            ) : (
              <>
                <div className="border rounded-md overflow-hidden">
                  <table className="w-full text-xs">
                    <thead className="bg-muted">
                      <tr>
                        <th className="px-2 py-1 text-left">Strike</th>
                        <th className="px-2 py-1 text-right">Bid</th>
                        <th className="px-2 py-1 text-right">Mark</th>
                        <th className="px-2 py-1 text-right">Ask</th>
                        <th className="px-2 py-1 text-right">Delta</th>
                      </tr>
                    </thead>
                    <tbody>
                      {quotes.length === 0 ? (
                        <tr>
                          <td colSpan={5} className="px-2 py-4 text-center text-muted-foreground">
                            No quotes available
                          </td>
                        </tr>
                      ) : (
                        quotes.map((quote) => (
                          <tr
                            key={quote.strike}
                            className={`border-t hover:bg-muted/50 ${
                              quote.offset === 0 ? 'bg-primary/5 font-semibold' : ''
                            }`}
                          >
                            <td className="px-2 py-1">
                              {quote.strike.toFixed(0)}
                              {quote.offset === 0 && <span className="ml-1 text-xs text-primary">ATM</span>}
                            </td>
                            <td className="px-2 py-1 text-right">${quote.bid.toFixed(2)}</td>
                            <td className="px-2 py-1 text-right">${quote.mark.toFixed(2)}</td>
                            <td className="px-2 py-1 text-right">${quote.ask.toFixed(2)}</td>
                            <td className="px-2 py-1 text-right">{quote.delta.toFixed(3)}</td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
                <div className="text-xs text-muted-foreground mt-1 flex items-center justify-between">
                  <span>Prices update every 10 seconds or when SPX price changes</span>
                  {loadingQuotes && <span className="text-primary">Refreshing...</span>}
                </div>
              </>
            )}
          </div>

          {/* Entry Price Mode */}
          <div>
            <label className="text-sm font-medium mb-2 block">Entry Price</label>
            <div className="grid grid-cols-2 gap-2 mb-3">
              <button
                type="button"
                onClick={() => {
                  setEntryPriceMode('option')
                  setCustomSpxPrice('')
                }}
                className={`py-2 px-4 rounded-md border-2 font-medium transition-all text-sm ${
                  entryPriceMode === 'option'
                    ? 'border-primary bg-primary/10 text-primary'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                Option Price
              </button>
              <button
                type="button"
                onClick={() => {
                  setEntryPriceMode('spx')
                  setLimitPrice('')
                }}
                className={`py-2 px-4 rounded-md border-2 font-medium transition-all text-sm ${
                  entryPriceMode === 'spx'
                    ? 'border-primary bg-primary/10 text-primary'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                SPX Price
              </button>
            </div>

            {entryPriceMode === 'option' ? (
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-sm">$</span>
                  <input
                    type="number"
                    step="0.01"
                    value={limitPrice}
                    onChange={(e) => setLimitPrice(e.target.value)}
                    placeholder="Enter option limit price"
                    className="flex-1 px-3 py-2 bg-background border rounded-md text-sm"
                  />
                </div>
                <div className="text-xs text-muted-foreground mt-1">
                  Option limit price (defaults to ATM mark)
                </div>
              </div>
            ) : (
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-sm">$</span>
                  <input
                    type="number"
                    step="0.01"
                    value={customSpxPrice}
                    onChange={(e) => setCustomSpxPrice(e.target.value)}
                    placeholder={`Current: ${currentPrice?.toFixed(2) || '—'}`}
                    className="flex-1 px-3 py-2 bg-background border rounded-md text-sm"
                  />
                </div>
                <div className="text-xs text-muted-foreground mt-1">
                  SPX price for trade entry (quotes will refresh)
                </div>
              </div>
            )}
          </div>

          {/* Target Mode Toggle */}
          <div>
            <label className="text-sm font-medium mb-2 block">Trade Management Mode</label>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setTargetMode('spx_price')}
                className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                  targetMode === 'spx_price'
                    ? 'border-primary bg-primary/10 text-primary'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                SPX Price Levels
              </button>
              <button
                type="button"
                onClick={() => setTargetMode('option_pct')}
                className={`py-3 px-4 rounded-md border-2 font-medium transition-all ${
                  targetMode === 'option_pct'
                    ? 'border-primary bg-primary/10 text-primary'
                    : 'border-border bg-background hover:bg-muted'
                }`}
              >
                Option % Gains
              </button>
            </div>
            <div className="text-xs text-muted-foreground mt-1">
              {targetMode === 'spx_price'
                ? 'Exit when SPX hits price levels (easier to watch on charts)'
                : 'Exit when option gains/loses % value (legacy mode)'}
            </div>
          </div>

          {/* SPX Price Inputs (conditional) */}
          {targetMode === 'spx_price' && (
            <div className="space-y-4 border-t pt-4">
              {/* Current Price Reference */}
              <div className="bg-muted p-3 rounded">
                <div className="text-xs text-muted-foreground mb-1">Current SPX</div>
                <div className="text-lg font-mono font-semibold">${currentPrice?.toFixed(2) || '—'}</div>
              </div>

              {/* Profit Target (optional) */}
              <div>
                <label className="text-sm font-medium mb-2 block">
                  Profit Target (SPX Price) <span className="text-xs text-muted-foreground">Optional</span>
                </label>
                <input
                  type="number"
                  step="0.25"
                  value={spxProfitTarget}
                  onChange={(e) => setSpxProfitTarget(e.target.value)}
                  placeholder={direction === 'bullish'
                    ? `e.g., ${currentPrice ? (currentPrice + 25).toFixed(2) : '—'} (+25 pts)`
                    : `e.g., ${currentPrice ? (currentPrice - 25).toFixed(2) : '—'} (-25 pts)`}
                  className="w-full px-3 py-2 border rounded font-mono"
                />
                <div className="text-xs text-muted-foreground mt-1">
                  {direction === 'bullish'
                    ? '↑ Call exits when SPX rises to this price'
                    : '↓ Put exits when SPX falls to this price'}
                </div>
              </div>

              {/* Stop Loss (required) */}
              <div>
                <label className="text-sm font-medium mb-2 block">
                  Stop Loss (SPX Price) <span className="text-xs text-red-500">Required</span>
                </label>
                <input
                  type="number"
                  step="0.25"
                  value={spxStopLoss}
                  onChange={(e) => setSpxStopLoss(e.target.value)}
                  placeholder={direction === 'bullish'
                    ? `e.g., ${currentPrice ? (currentPrice - 15).toFixed(2) : '—'} (-15 pts)`
                    : `e.g., ${currentPrice ? (currentPrice + 15).toFixed(2) : '—'} (+15 pts)`}
                  className="w-full px-3 py-2 border rounded font-mono"
                />
                <div className="text-xs text-muted-foreground mt-1">
                  {direction === 'bullish'
                    ? '↓ Call exits when SPX falls to this price'
                    : '↑ Put exits when SPX rises to this price'}
                </div>
              </div>

              {/* Quick Presets */}
              <div>
                <label className="text-xs text-muted-foreground mb-2 block">Quick Set:</label>
                <div className="grid grid-cols-3 gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      if (currentPrice) {
                        const dir = direction === 'bullish' ? 1 : -1
                        setSpxProfitTarget((currentPrice + (25 * dir)).toFixed(2))
                        setSpxStopLoss((currentPrice - (15 * dir)).toFixed(2))
                      }
                    }}
                    className="px-2 py-1 text-xs border rounded hover:bg-muted"
                  >
                    ±25 / ∓15
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      if (currentPrice) {
                        const dir = direction === 'bullish' ? 1 : -1
                        setSpxProfitTarget((currentPrice + (50 * dir)).toFixed(2))
                        setSpxStopLoss((currentPrice - (25 * dir)).toFixed(2))
                      }
                    }}
                    className="px-2 py-1 text-xs border rounded hover:bg-muted"
                  >
                    ±50 / ∓25
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      if (currentPrice) {
                        const dir = direction === 'bullish' ? 1 : -1
                        setSpxProfitTarget('')
                        setSpxStopLoss((currentPrice - (30 * dir)).toFixed(2))
                      }
                    }}
                    className="px-2 py-1 text-xs border rounded hover:bg-muted"
                  >
                    Runner ∓30
                  </button>
                </div>
                <div className="text-xs text-muted-foreground mt-1">
                  ± means in profit direction, ∓ means against
                </div>
              </div>
            </div>
          )}

          {/* Trade Details */}
          <div className="bg-muted rounded-md p-4 space-y-2 text-sm">
            <div className="flex justify-between">
              <span className="text-muted-foreground">Ticker</span>
              <span className="font-medium">SPX</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Expiration</span>
              <span className="font-medium">DTE0 (Today)</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Current Price</span>
              <span className="font-medium">${currentPrice?.toFixed(2) ?? '—'}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">Type</span>
              <span className={`font-medium ${direction === 'bullish' ? 'text-green-500' : 'text-red-500'}`}>
                {direction === 'bullish' ? 'Call' : 'Put'}
              </span>
            </div>
          </div>
        </div>

        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => handleDialogClose(false)}
            disabled={submitting}
          >
            Cancel
          </Button>
          <Button
            onClick={handleInitialSubmit}
            disabled={!currentPrice || submitting}
            className="bg-green-600 hover:bg-green-700 text-white"
          >
            Review Order
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
