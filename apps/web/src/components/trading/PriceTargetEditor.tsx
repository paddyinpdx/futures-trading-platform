import { api } from '@/api/client'
import type { Level } from '@/api/types'
import type { Zone } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useSystemStore } from '@/stores/useSystemStore'
import { AlertTriangle, Check, Loader2 } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'

/** Prior-day levels: stored on day N but relevant for trading on day N+1.
 *  Mirrors PRIOR_DAY_LEVELS in constants/levels.py. */
const PRIOR_DAY_LEVELS = new Set([
  'prior_rth_high',
  'prior_rth_low',
  'settlement',
  'prior_halfback',
  'poc',
  'vah',
  'val',
  'D8EMA',
  'D21EMA',
  'D50SMA',
  'D200SMA',
  'rvw_m',
  'rvw_q',
  'rvw_y',
])

function isLevelStale(level: { name: string; timestamp: string }): boolean {
  const levelDate = new Date(level.timestamp)
  const today = new Date()
  // Zero out time for date-only comparison
  const levelDay = new Date(levelDate.getFullYear(), levelDate.getMonth(), levelDate.getDate())
  const todayDay = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  const diffDays = Math.round((todayDay.getTime() - levelDay.getTime()) / 86_400_000)

  if (PRIOR_DAY_LEVELS.has(level.name)) {
    // Prior-day levels: allow today or up to 3 days ago (covers weekends)
    return diffDays > 3
  }
  // All other levels must be from today
  return diffDays > 0
}

interface PriceTargetEditorProps {
  isOpen: boolean
  onClose: () => void
  tradeId?: string
  ticker: string
  currentPrice: number
  direction: 'long' | 'short'
  currentTarget?: number | null
  currentStop?: number | null
  initialMode?: 'target' | 'stop'
  emaLevel?: number | null
  emaExitEnabled?: boolean
  entryPrice?: number
  remainingQuantity?: number
  initialQuantity?: number
  onUpdate?: () => void
  /** When provided, returns the exit config instead of calling trade APIs */
  onSelect?: (
    config: { targets?: { points: number; quantity: number }[]; stopPrice?: number } | null,
  ) => void
  /** Pre-populate target editor with existing take-profit targets */
  initialTargets?: { points: number; quantity: number }[]
}

export function PriceTargetEditor({
  isOpen,
  onClose,
  tradeId,
  ticker,
  currentPrice,
  direction,
  currentTarget,
  currentStop,
  initialMode = 'target',
  emaLevel,
  emaExitEnabled = false,
  entryPrice,
  remainingQuantity,
  initialQuantity,
  onUpdate,
  onSelect,
  initialTargets,
}: PriceTargetEditorProps) {
  const [mode, setMode] = useState<'target' | 'stop'>(initialMode)
  const [selectedValue, setSelectedValue] = useState<number | null>(null)
  const [customPrice, setCustomPrice] = useState('')
  const [levels, setLevels] = useState<Level[]>([])
  const [zones, setZones] = useState<Zone[]>([])
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [livePrice, setLivePrice] = useState<number>(currentPrice)
  const [openPrice, setOpenPrice] = useState<number>(currentPrice)
  const [emaEnabled, setEmaEnabled] = useState(emaExitEnabled)
  const [togglingEma, setTogglingEma] = useState(false)
  const levelsScrollRef = useRef<HTMLDivElement>(null)
  const [levelsCanScroll, setLevelsCanScroll] = useState(false)
  const [selectedLevelName, setSelectedLevelName] = useState<string | null>(null)

  // Take profit quantity state (target mode only)
  const posQty = remainingQuantity ?? initialQuantity ?? 1
  const [firstQty, setFirstQty] = useState(posQty)
  const [remainderEnabled, setRemainderEnabled] = useState(false)
  const [remainderQty, setRemainderQty] = useState(1)
  const [remainderPts, setRemainderPts] = useState(40)

  const checkLevelsScroll = useCallback(() => {
    const el = levelsScrollRef.current
    if (!el) return
    setLevelsCanScroll(el.scrollHeight - el.scrollTop - el.clientHeight > 8)
  }, [])

  // Load levels and zones — snapshot price at open time so levels don't shift
  useEffect(() => {
    if (isOpen) {
      const storePrice = useSystemStore.getState().tickerPrices[ticker]?.current
      const effectivePrice = currentPrice || storePrice || 0
      setOpenPrice(effectivePrice)
      setLivePrice(effectivePrice)
      setMode(initialMode)
      loadData()
      setEmaEnabled(emaExitEnabled)
      // Pre-populate stop value when editing an existing stop
      if (initialMode === 'stop' && currentStop) {
        setSelectedValue(currentStop)
        setCustomPrice(String(currentStop))
      } else {
        setSelectedValue(null)
        setCustomPrice('')
      }
      // Reset TP quantity state — pre-populate from initialTargets if provided
      const qty = remainingQuantity ?? initialQuantity ?? 1
      if (initialTargets && initialTargets.length > 0) {
        setFirstQty(initialTargets[0].quantity)
        if (initialTargets.length > 1) {
          setRemainderEnabled(true)
          setRemainderQty(initialTargets[1].quantity)
          setRemainderPts(initialTargets[1].points)
        } else {
          setRemainderEnabled(false)
          setRemainderQty(1)
          setRemainderPts(40)
        }
        // Pre-select the price from the first target (only in target mode)
        if (initialMode === 'target') {
          const entry = entryPrice ?? effectivePrice
          const targetPrice = direction === 'long'
            ? entry + initialTargets[0].points
            : entry - initialTargets[0].points
          setSelectedValue(targetPrice)
        }
      } else {
        setFirstQty(qty)
        setRemainderEnabled(false)
        setRemainderQty(1)
        setRemainderPts(40)
      }
    }
  }, [isOpen, initialMode, emaExitEnabled]) // eslint-disable-line react-hooks/exhaustive-deps -- loadData is stable (no reactive deps)

  useEffect(() => {
    checkLevelsScroll()
  }, [levels, checkLevelsScroll])

  // Reload data when mode changes (but not on initial open with pre-populated targets)
  const initialOpenRef = useRef(false)
  useEffect(() => {
    if (isOpen) {
      if (initialOpenRef.current) {
        // Mode changed after dialog was already open — reset selection
        setSelectedValue(null)
        setCustomPrice('')
      }
      initialOpenRef.current = true
    } else {
      initialOpenRef.current = false
    }
  }, [mode, isOpen])

  // Poll for live price updates
  useEffect(() => {
    if (!isOpen) return

    // No trade — use system store ticker prices, with API fallback
    if (!tradeId) {
      const update = async () => {
        const storePrice = useSystemStore.getState().tickerPrices[ticker]?.current
        if (storePrice) {
          setLivePrice(storePrice)
        } else {
          // Fallback: fetch from API if store has no price
          try {
            const data = await api.getTickerPrice(ticker)
            if (data.price) setLivePrice(data.price)
          } catch {
            // Will retry on next interval
          }
        }
      }
      update()
      const interval = setInterval(update, 3000)
      return () => clearInterval(interval)
    }

    const fetchLivePrice = async () => {
      try {
        const response = await api.getOpenPositions()
        const currentPosition = response.positions.find(p => p.id === tradeId)
        if (currentPosition?.current_price) {
          setLivePrice(currentPosition.current_price)
        }
      } catch (error) {
        console.error('Failed to fetch live price:', error)
      }
    }

    // Fetch immediately
    fetchLivePrice()

    // Then poll every 5 seconds
    const interval = setInterval(fetchLivePrice, 5000)

    return () => clearInterval(interval)
  }, [isOpen, tradeId, ticker])

  const loadData = async () => {
    setLoading(true)
    try {
      // If no price available, fetch directly from API
      const needsPrice = !openPrice && !useSystemStore.getState().tickerPrices[ticker]?.current
      const globalDate = useSystemStore.getState().globalDate
      const [levelsData, zonesData, priceData] = await Promise.all([
        api.getLevels(ticker, globalDate),
        api.getZones(ticker),
        needsPrice ? api.getTickerPrice(ticker).catch(() => null) : null,
      ])
      setLevels(levelsData)
      setZones(zonesData)
      if (priceData?.price) {
        setOpenPrice(priceData.price)
        setLivePrice(priceData.price)
      }
    } catch (error) {
      console.error('Failed to load levels and zones:', error)
    } finally {
      setLoading(false)
    }
  }

  // Show nearby levels filtered by direction: stops show only wrong-side levels, targets show only profit-side
  // Use openPrice (snapshotted at dialog open) for filtering so levels don't shift as price ticks
  const maxDistance = openPrice > 0 ? Math.round(openPrice * 0.01) : 9999

  // Build set of prices from initialTargets so edited targets always appear
  const initialTargetPrices = useRef(new Set<number>())
  useEffect(() => {
    if (isOpen && initialTargets && initialTargets.length > 0 && entryPrice) {
      const prices = new Set<number>()
      for (const t of initialTargets) {
        const p = direction === 'long' ? entryPrice + t.points : entryPrice - t.points
        prices.add(Math.round(p * 100) / 100)
      }
      initialTargetPrices.current = prices
    } else if (!isOpen) {
      initialTargetPrices.current = new Set()
    }
  }, [isOpen, initialTargets, entryPrice, direction])

  const getRelevantLevels = () => {
    // Exclude intraday moving averages (e.g. 5m8EMA, 1m50SMA, 15m150SMA) — only show daily+ MAs
    const INTRADAY_MA_PATTERN = /^\d+m\d+/i
    const editPrices = initialTargetPrices.current
    return levels.filter(l => {
      if (l.name === 'prior_rth_close') return false
      if (INTRADAY_MA_PATTERN.test(l.name)) return false
      // Always include levels matching existing targets being edited
      const rounded = Math.round(l.price * 100) / 100
      if (editPrices.size > 0 && editPrices.has(rounded)) return true
      const distance = Math.abs(l.price - openPrice)
      if (distance > maxDistance) return false
      // Filter by directional validity
      if (mode === 'stop') {
        // Stops: longs need below price, shorts need above price
        return direction === 'long' ? l.price < openPrice : l.price > openPrice
      }
      // Targets: longs need above price, shorts need below price
      return direction === 'long' ? l.price > openPrice : l.price < openPrice
    }).sort((a, b) => b.price - a.price)
  }

  const getRelevantZones = () => {
    return zones.filter(z => {
      const midpoint = (z.top + z.bottom) / 2
      const distance = Math.abs(midpoint - openPrice)
      if (distance > maxDistance) return false
      // Filter by directional validity using the relevant edge price
      const relevantPrice = Math.abs(z.top - openPrice) < Math.abs(z.bottom - openPrice)
        ? z.top
        : z.bottom
      if (mode === 'stop') {
        return direction === 'long' ? relevantPrice < openPrice : relevantPrice > openPrice
      }
      return direction === 'long' ? relevantPrice > openPrice : relevantPrice < openPrice
    }).sort((a, b) => b.top - a.top)
  }

  const relevantLevels = getRelevantLevels()
  const relevantZones = getRelevantZones()

  const validatePrice = (price: number): string | null => {
    if (mode === 'target') {
      // For targets: longs want prices above, shorts want prices below
      if (direction === 'long' && price <= livePrice) {
        return `Target must be above current price ($${livePrice.toFixed(2)})`
      }
      if (direction === 'short' && price >= livePrice) {
        return `Target must be below current price ($${livePrice.toFixed(2)})`
      }
    } else {
      // For stops: longs want prices below, shorts want prices above
      if (direction === 'long' && price >= livePrice) {
        return `Stop must be below current price ($${livePrice.toFixed(2)})`
      }
      if (direction === 'short' && price <= livePrice) {
        return `Stop must be above current price ($${livePrice.toFixed(2)})`
      }
    }
    return null
  }

  const handleToggleEma = async () => {
    setTogglingEma(true)
    try {
      const newEnabled = !emaEnabled
      await api.updateExitConditions(tradeId!, newEnabled ? ['ema_exit'] : [])
      setEmaEnabled(newEnabled)
      onUpdate?.()
    } catch (error) {
      console.error('Failed to toggle EMA exit:', error)
    } finally {
      setTogglingEma(false)
    }
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      const price: number | null = selectedValue
      if (price === null) return

      const validationError = validatePrice(price)
      if (validationError) {
        alert(validationError)
        return
      }

      // Selection mode: return structured config without calling trade APIs
      if (onSelect) {
        if (mode === 'target') {
          const entry = entryPrice ?? openPrice
          const firstPoints = direction === 'long' ? price - entry : entry - price
          const targets: { points: number; quantity: number }[] = [
            { points: firstPoints, quantity: firstQty },
          ]
          if (remainderEnabled && remainderQty > 0) {
            targets.push({ points: remainderPts, quantity: remainderQty })
          }
          onSelect({ targets })
        } else {
          onSelect({ stopPrice: price })
        }
        onClose()
        return
      }

      if (mode === 'target') {
        // Build targets array with level identifier
        const entry = entryPrice ?? openPrice
        const firstPoints = direction === 'long' ? price - entry : entry - price
        const level = selectedLevelName ?? 'custom'
        const targets: { points: number; quantity: number; level: string }[] = [
          { points: firstPoints, quantity: firstQty, level },
        ]
        if (remainderEnabled && remainderQty > 0) {
          targets.push({ points: remainderPts, quantity: remainderQty, level: 'custom' })
        }
        await api.updateTargets(tradeId!, targets)
      } else {
        await api.updatePriceStopLoss(tradeId!, price)
      }
      onUpdate?.()
      onClose()
    } catch (error) {
      console.error('Failed to update:', error)
    } finally {
      setSaving(false)
    }
  }

  const handleRemoveTarget = async () => {
    setSaving(true)
    try {
      if (onSelect) {
        onSelect(null) // Signal removal
        onClose()
        return
      }
      await api.updatePriceProfitTarget(tradeId!, null)
      onUpdate?.()
      onClose()
    } catch (error) {
      console.error('Failed to remove target:', error)
    } finally {
      setSaving(false)
    }
  }

  const handleCustomSubmit = () => {
    const price = parseFloat(customPrice)
    if (!isNaN(price)) {
      const validationError = validatePrice(price)
      if (validationError) {
        alert(validationError)
        return
      }
      setSelectedValue(price)
      setSelectedLevelName(null) // Custom price, no named level
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent className='max-w-3xl max-h-[85vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <DialogTitle className='text-xl'>
            {mode === 'target'
              ? `Set Profit Target for ${direction === 'long' ? 'Long' : 'Short'} ${ticker}`
              : `Set Stop Loss for ${direction === 'long' ? 'Long' : 'Short'} ${ticker}`}
          </DialogTitle>
          <div className='text-sm text-muted-foreground mt-2'>
            Current Price:{' '}
            <span className='font-semibold'>
              {livePrice > 0 ? `$${livePrice.toFixed(2)}` : '—'}
            </span>
          </div>
        </DialogHeader>

        <div className='flex-1 overflow-y-auto space-y-4'>
          {loading && (
            <div className='flex justify-center py-8'>
              <Loader2 className='h-6 w-6 animate-spin text-muted-foreground' />
            </div>
          )}

          {/* Levels Section */}
          <div>
            <h3 className='text-sm font-semibold mb-3'>
              Levels ({relevantLevels.length}){' '}
              <span className='text-xs text-muted-foreground font-normal'>
                within {maxDistance}{' '}
                points{livePrice > 0 ? ` (~${(maxDistance / livePrice * 100).toFixed(1)}%)` : ''}
              </span>
            </h3>
            {relevantLevels.length === 0 && (
              <div className='text-sm text-muted-foreground py-2'>No nearby levels</div>
            )}
            <div className='relative'>
              <div
                ref={levelsScrollRef}
                onScroll={checkLevelsScroll}
                className='space-y-2 max-h-[470px] overflow-y-auto'
              >
                {relevantLevels.map((level) => {
                  const isSelected = selectedValue === level.price
                  const distance = level.price - livePrice
                  const stale = level.timestamp ? isLevelStale(level) : false
                  return (
                    <button
                      key={`${level.name}:${level.price}`}
                      onClick={() => {
                        const validationError = validatePrice(level.price)
                        if (validationError) {
                          alert(validationError)
                          return
                        }
                        setSelectedValue(level.price)
                        setSelectedLevelName(level.name)
                      }}
                      className={`w-full flex items-center justify-between p-3 rounded-lg border-2 transition-all hover:border-primary/50 ${
                        isSelected
                          ? 'border-primary bg-primary/5'
                          : 'border-border hover:bg-muted/50'
                      }`}
                    >
                      <div className='flex items-center gap-3'>
                        {isSelected && <Check size={18} className='text-primary' />}
                        <div className='text-left'>
                          <div className='font-medium'>{level.display_name || level.name}</div>
                          <div
                            className={`text-xs flex items-center gap-1 ${
                              stale ? 'text-yellow-500' : 'text-muted-foreground'
                            }`}
                          >
                            {stale && <AlertTriangle size={12} />}
                            {level.timestamp
                              ? new Date(level.timestamp).toLocaleDateString('en-US', {
                                month: 'short',
                                day: 'numeric',
                              })
                                + ' '
                                + new Date(level.timestamp).toLocaleTimeString('en-US', {
                                  hour: '2-digit',
                                  minute: '2-digit',
                                  hour12: false,
                                })
                              : level.source}
                          </div>
                        </div>
                      </div>
                      <div className='text-right'>
                        <div className='font-semibold text-lg'>${level.price.toFixed(2)}</div>
                        <div className='text-xs text-green-600'>
                          {Math.abs(distance).toFixed(1)} pts {distance > 0 ? 'above' : 'below'}
                        </div>
                      </div>
                    </button>
                  )
                })}
              </div>
              {levelsCanScroll && (
                <div className='absolute bottom-0 left-0 right-0 h-16 bg-gradient-to-t from-card to-transparent pointer-events-none' />
              )}
            </div>
          </div>

          {/* Zones Section */}
          <div>
            <h3 className='text-sm font-semibold mb-3'>
              Zones ({relevantZones.length}){' '}
              <span className='text-xs text-muted-foreground font-normal'>
                within {maxDistance}{' '}
                points{livePrice > 0 ? ` (~${(maxDistance / livePrice * 100).toFixed(1)}%)` : ''}
              </span>
            </h3>
            <div className='space-y-2'>
              {relevantZones.map((zone) => {
                // Use the zone edge nearest to current price
                const relevantPrice =
                  Math.abs(zone.top - openPrice) < Math.abs(zone.bottom - openPrice)
                    ? zone.top
                    : zone.bottom
                const isSelected = selectedValue === relevantPrice
                const distance = relevantPrice - livePrice
                return (
                  <button
                    key={`${zone.zone_type}:${zone.top}:${zone.bottom}`}
                    onClick={() => {
                      const validationError = validatePrice(relevantPrice)
                      if (validationError) {
                        alert(validationError)
                        return
                      }
                      setSelectedValue(relevantPrice)
                      // Build zone level name (e.g., "fvg_bull")
                      setSelectedLevelName(`fvg_${zone.direction}`)
                    }}
                    className={`w-full flex items-center justify-between p-3 rounded-lg border-2 transition-all hover:border-primary/50 ${
                      isSelected
                        ? 'border-primary bg-primary/5'
                        : 'border-border hover:bg-muted/50'
                    }`}
                  >
                    <div className='flex items-center gap-3'>
                      {isSelected && <Check size={18} className='text-primary' />}
                      <div className='text-left'>
                        <div className='font-medium capitalize'>{zone.direction} Zone</div>
                        <div className='text-xs text-muted-foreground'>
                          ${zone.top.toFixed(2)} - ${zone.bottom.toFixed(2)}
                          {zone.timestamp && (
                            <>
                              &middot; {new Date(zone.timestamp).toLocaleDateString('en-US', {
                                month: 'short',
                                day: 'numeric',
                              })}
                            </>
                          )}
                        </div>
                      </div>
                    </div>
                    <div className='text-right'>
                      <div className='font-semibold text-lg'>${relevantPrice.toFixed(2)}</div>
                      <div className='text-xs text-green-600'>
                        {Math.abs(distance).toFixed(1)} pts {distance > 0 ? 'above' : 'below'}
                      </div>
                    </div>
                  </button>
                )
              })}
            </div>
            {relevantZones.length === 0 && (
              <div className='text-sm text-muted-foreground py-2'>No nearby zones</div>
            )}
          </div>

          {/* Custom Price Entry */}
          <div className='border rounded-lg p-4 bg-card'>
            <label className='text-sm font-semibold mb-2 block'>
              Custom {mode === 'target' ? 'Target' : 'Stop'}
            </label>
            <div className='flex gap-2 items-center'>
              <input
                type='number'
                step='0.25'
                value={customPrice}
                onChange={(e) => setCustomPrice(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleCustomSubmit()}
                className='w-32 px-3 py-2 border border-border rounded-md bg-background'
              />
              <Button
                onClick={handleCustomSubmit}
                disabled={!customPrice}
                className='h-10 bg-blue-500 hover:bg-blue-600 text-white'
              >
                Use
              </Button>
            </div>
            {selectedValue !== null && customPrice && parseFloat(customPrice) === selectedValue
              && (
                <div className='mt-2 text-sm text-green-600 flex items-center gap-1'>
                  <Check size={16} /> Selected: ${selectedValue.toFixed(2)}
                </div>
              )}
          </div>

          {/* Take Profit Quantities (target mode only, when position has multiple contracts) */}
          {mode === 'target' && posQty > 1 && selectedValue !== null && (
            <div className='border rounded-lg p-4 bg-card space-y-3'>
              <label className='text-sm font-semibold block'>Take Profit Configuration</label>
              {/* First target line */}
              <div className='flex items-center gap-2 text-sm'>
                <span className='text-muted-foreground'>Sell</span>
                <input
                  type='number'
                  min='1'
                  max={posQty}
                  step='1'
                  value={firstQty}
                  onChange={(e) =>
                    setFirstQty(Math.max(1, Math.min(posQty, parseInt(e.target.value) || 1)))}
                  className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                />
                <span className='text-muted-foreground'>at ${selectedValue.toFixed(2)}</span>
              </div>
              {/* Remainder line */}
              <div className='flex items-center gap-2 text-sm'>
                <input
                  type='checkbox'
                  checked={remainderEnabled}
                  onChange={(e) => {
                    setRemainderEnabled(e.target.checked)
                    if (e.target.checked) {
                      setRemainderQty(Math.max(1, posQty - firstQty))
                    }
                  }}
                  className='h-4 w-4'
                />
                {remainderEnabled
                  ? (
                    <>
                      <span className='text-muted-foreground'>Sell</span>
                      <input
                        type='number'
                        min='1'
                        max={posQty - firstQty}
                        step='1'
                        value={remainderQty}
                        onChange={(e) =>
                          setRemainderQty(Math.max(1, parseInt(e.target.value) || 1))}
                        className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                      />
                      <span className='text-muted-foreground'>more at an additional</span>
                      <input
                        type='number'
                        min='1'
                        step='1'
                        value={remainderPts}
                        onChange={(e) =>
                          setRemainderPts(Math.max(1, parseFloat(e.target.value) || 40))}
                        className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                      />
                      <span className='text-muted-foreground'>pts</span>
                    </>
                  )
                  : (
                    <span className='text-muted-foreground/50'>
                      Sell more at an additional fixed points
                    </span>
                  )}
              </div>
              {/* Runner note */}
              {remainderEnabled && (() => {
                const runners = posQty - firstQty - remainderQty
                if (runners > 0) {
                  return (
                    <div className='text-xs text-muted-foreground ml-6'>
                      This may leave {runners} runner{runners !== 1 ? 's' : ''}
                    </div>
                  )
                }
                return null
              })()}
              {/* Validation */}
              {remainderEnabled && firstQty + remainderQty > posQty && (
                <div className='text-xs text-red-500 font-medium'>
                  Total quantity ({firstQty + remainderQty}) exceeds remaining contracts ({posQty})
                </div>
              )}
            </div>
          )}

          {/* EMA Exit Condition (stop mode only) */}
          {mode === 'stop' && emaLevel != null && (
            <div className='border rounded-lg p-4 bg-card'>
              <label className='text-sm font-semibold mb-2 block'>Exit Condition</label>
              <label className='flex items-center gap-3 cursor-pointer'>
                <input
                  type='checkbox'
                  checked={emaEnabled}
                  onChange={handleToggleEma}
                  disabled={togglingEma}
                  className='h-4 w-4 rounded border-border'
                />
                <div className='flex-1'>
                  <div className='text-sm font-medium'>
                    Loss of EMA
                    {togglingEma && (
                      <span className='text-xs text-muted-foreground ml-2'>Saving...</span>
                    )}
                  </div>
                  <div className='text-xs text-muted-foreground'>
                    ${emaLevel.toFixed(2)} &mdash;{' '}
                    <span className={emaLevel > livePrice ? 'text-green-600' : 'text-red-600'}>
                      {Math.abs(emaLevel - livePrice).toFixed(1)} pts{' '}
                      {emaLevel > livePrice ? 'above' : 'below'}
                    </span>
                  </div>
                </div>
              </label>
            </div>
          )}
        </div>

        {/* Actions */}
        <div className='flex gap-2 pt-4 border-t mt-4'>
          {mode === 'target' && currentTarget && (
            <Button
              variant='outline'
              onClick={handleRemoveTarget}
              disabled={saving}
              className='text-red-500 hover:text-red-600'
            >
              Remove Target
            </Button>
          )}
          <div className='flex-1' />
          <Button variant='outline' onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button
            onClick={handleSave}
            disabled={saving || selectedValue === null}
          >
            {saving ? 'Saving...' : `Set ${mode === 'target' ? 'Target' : 'Stop'}`}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
