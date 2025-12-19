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

interface ManualTradeDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function ManualTradeDialog({ open, onOpenChange }: ManualTradeDialogProps) {
  const { currentPrice } = useSystemStore()
  const [direction, setDirection] = useState<'bullish' | 'bearish'>('bullish')
  const [confidence, setConfidence] = useState(75)
  const [limitPrice, setLimitPrice] = useState<string>('')
  const [submitting, setSubmitting] = useState(false)
  const [showConfirmation, setShowConfirmation] = useState(false)
  const [quotes, setQuotes] = useState<OptionQuote[]>([])
  const [loadingQuotes, setLoadingQuotes] = useState(false)
  const [lastFetchedPrice, setLastFetchedPrice] = useState<number | null>(null)

  const handleInitialSubmit = () => {
    if (!currentPrice) {
      toast.error('Current SPX price not available')
      return
    }

    // Log the API request details
    const requestData = {
      ticker: 'SPX',
      direction,
      price: currentPrice,
      confidence,
      optionType: direction === 'bullish' ? 'CALL' : 'PUT',
      dte: 0,
    }

    console.log('=== Schwab API Request Preview ===')
    console.log('Trade Parameters:', requestData)
    console.log('Endpoint: POST /trades/manual')
    console.log('Will fetch ATM strike for SPX at $' + currentPrice.toFixed(2))
    console.log('Option Type:', requestData.optionType)
    console.log('Expiration: DTE0 (same day)')
    console.log('================================')

    setShowConfirmation(true)
  }

  const handleFinalConfirm = async () => {
    if (!currentPrice) return

    setSubmitting(true)
    try {
      await api.openManualTrade({
        ticker: 'SPX',
        direction,
        price: currentPrice,
        confidence,
      })
      toast.success(`${direction === 'bullish' ? 'Call' : 'Put'} trade opened at $${currentPrice.toFixed(2)}`)
      onOpenChange(false)
      setShowConfirmation(false)
      // Reset form
      setDirection('bullish')
      setConfidence(75)
    } catch (error) {
      console.error('Failed to open manual trade:', error)
      toast.error('Failed to open trade')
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
    }
    onOpenChange(open)
  }

  // Fetch option quotes when dialog opens or when price/direction changes
  useEffect(() => {
    const fetchQuotes = async () => {
      if (!open || !currentPrice) return

      // Only fetch if price changed significantly or direction changed
      if (lastFetchedPrice && Math.abs(currentPrice - lastFetchedPrice) < 1) {
        return
      }

      setLoadingQuotes(true)
      try {
        const data = await api.getOptionQuotes('SPX', currentPrice, direction)
        if (data.error) {
          console.error('Quote API error:', data.error)
          toast.error('Failed to load quotes: ' + data.error)
        } else if (data.strikes) {
          setQuotes(data.strikes)
          setLastFetchedPrice(currentPrice)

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
        toast.error('Failed to load option quotes. Check Schwab authentication.')
      } finally {
        setLoadingQuotes(false)
      }
    }

    fetchQuotes()
  }, [open, currentPrice, direction])

  // Refresh quotes every 10 seconds while dialog is open
  useEffect(() => {
    if (!open) return

    const interval = setInterval(async () => {
      if (!currentPrice) return

      try {
        const data = await api.getOptionQuotes('SPX', currentPrice, direction)
        if (data.strikes) {
          setQuotes(data.strikes)
        }
      } catch (error) {
        console.error('Failed to refresh quotes:', error)
      }
    }, 10000)

    return () => clearInterval(interval)
  }, [open, currentPrice, direction])

  if (showConfirmation) {
    return (
      <Dialog open={open} onOpenChange={handleDialogClose}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Confirm Trade</DialogTitle>
            <DialogDescription>
              Review your order before submitting to Schwab
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 py-4">
            <div className="bg-yellow-500/10 border border-yellow-500/30 rounded-md p-4">
              <div className="text-sm font-semibold text-yellow-600 mb-2">⚠️ Order Preview</div>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Ticker</span>
                  <span className="font-mono font-medium">SPX</span>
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
                  <span className="text-muted-foreground">Underlying Price</span>
                  <span className="font-mono font-medium">${currentPrice?.toFixed(2)}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Strike Selection</span>
                  <span className="font-medium">ATM (Auto)</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Confidence</span>
                  <span className="font-medium">{confidence}%</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Limit Price</span>
                  <span className="font-mono font-medium">${limitPrice || 'Market'}</span>
                </div>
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
          <DialogTitle>Open Manual Trade</DialogTitle>
          <DialogDescription>
            <div className="flex items-center gap-2 mt-1">
              <span className="text-xs px-2 py-0.5 rounded-full bg-muted border">
                SPX: ${currentPrice?.toFixed(2) ?? '—'}
              </span>
              <span className="text-xs text-muted-foreground">DTE0</span>
            </div>
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-6 py-4">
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
              Option Prices {loadingQuotes && <span className="text-xs text-muted-foreground">(Loading...)</span>}
            </label>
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
                        {loadingQuotes ? 'Loading quotes...' : 'No quotes available'}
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
            <div className="text-xs text-muted-foreground mt-1">
              Prices update every 10 seconds or when SPX price changes
            </div>
          </div>

          {/* Limit Price Input */}
          <div>
            <label className="text-sm font-medium mb-2 block">Limit Price</label>
            <div className="flex items-center gap-2">
              <span className="text-sm">$</span>
              <input
                type="number"
                step="0.01"
                value={limitPrice}
                onChange={(e) => setLimitPrice(e.target.value)}
                placeholder="Enter limit price"
                className="flex-1 px-3 py-2 bg-background border rounded-md text-sm"
              />
            </div>
            <div className="text-xs text-muted-foreground mt-1">
              Default: ATM mark price
            </div>
          </div>

          {/* Confidence Slider */}
          <div>
            <label className="text-sm font-medium mb-2 block">
              Confidence: {confidence}%
            </label>
            <input
              type="range"
              min="0"
              max="100"
              step="5"
              value={confidence}
              onChange={(e) => setConfidence(Number(e.target.value))}
              className="w-full h-2 bg-muted rounded-lg appearance-none cursor-pointer accent-primary"
            />
            <div className="flex justify-between text-xs text-muted-foreground mt-1">
              <span>0%</span>
              <span>50%</span>
              <span>100%</span>
            </div>
          </div>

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
