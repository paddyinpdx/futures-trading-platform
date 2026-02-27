import { api } from '@/api/client'
import type { Level } from '@/api/types'
import type { Zone } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { AlertTriangle, Check, Loader2 } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'

/** RTH session levels are stored day N but relevant for day N+1 */
const RTH_SESSION_LEVELS = new Set([
  'prior_rth_high',
  'prior_rth_low',
  'settlement',
  'prior_halfback',
])

function isLevelStale(level: { name: string; timestamp: string }): boolean {
  const levelDate = new Date(level.timestamp)
  const today = new Date()
  // Zero out time for date-only comparison
  const levelDay = new Date(levelDate.getFullYear(), levelDate.getMonth(), levelDate.getDate())
  const todayDay = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  const diffDays = Math.round((todayDay.getTime() - levelDay.getTime()) / 86_400_000)

  if (RTH_SESSION_LEVELS.has(level.name)) {
    // RTH session levels: allow today or up to 3 days ago (covers weekends)
    return diffDays > 3
  }
  // All other levels must be from today
  return diffDays > 0
}

interface PriceTargetEditorProps {
  isOpen: boolean
  onClose: () => void
  tradeId: string
  ticker: string
  currentPrice: number
  direction: 'long' | 'short'
  currentTarget?: number | null
  currentStop?: number | null
  initialMode?: 'target' | 'stop'
  emaLevel?: number | null
  emaExitEnabled?: boolean
  onUpdate: () => void
}

export function PriceTargetEditor({
  isOpen,
  onClose,
  tradeId,
  ticker,
  currentPrice,
  direction,
  currentTarget,
  initialMode = 'target',
  emaLevel,
  emaExitEnabled = false,
  onUpdate,
}: PriceTargetEditorProps) {
  const [mode, setMode] = useState<'target' | 'stop'>(initialMode)
  const [selectedValue, setSelectedValue] = useState<number | null>(null)
  const [customPrice, setCustomPrice] = useState('')
  const [levels, setLevels] = useState<Level[]>([])
  const [zones, setZones] = useState<Zone[]>([])
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [livePrice, setLivePrice] = useState<number>(currentPrice)
  const [emaEnabled, setEmaEnabled] = useState(emaExitEnabled)
  const [togglingEma, setTogglingEma] = useState(false)
  const levelsScrollRef = useRef<HTMLDivElement>(null)
  const [levelsCanScroll, setLevelsCanScroll] = useState(false)

  const checkLevelsScroll = useCallback(() => {
    const el = levelsScrollRef.current
    if (!el) return
    setLevelsCanScroll(el.scrollHeight - el.scrollTop - el.clientHeight > 8)
  }, [])

  // Load levels and zones
  useEffect(() => {
    if (isOpen) {
      setMode(initialMode)
      loadData()
      setSelectedValue(null)
      setCustomPrice('')
      setEmaEnabled(emaExitEnabled)
    }
  }, [isOpen, initialMode, emaExitEnabled]) // eslint-disable-line react-hooks/exhaustive-deps -- loadData is stable (no reactive deps)

  useEffect(() => {
    checkLevelsScroll()
  }, [levels, checkLevelsScroll])

  // Reload data when mode changes
  useEffect(() => {
    if (isOpen) {
      setSelectedValue(null)
      setCustomPrice('')
    }
  }, [mode, isOpen])

  // Poll for live price updates
  useEffect(() => {
    if (!isOpen) return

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
  }, [isOpen, tradeId])

  const loadData = async () => {
    setLoading(true)
    try {
      const [levelsData, zonesData] = await Promise.all([
        api.getLevels(ticker),
        api.getZones(ticker),
      ])
      setLevels(levelsData)
      setZones(zonesData)
    } catch (error) {
      console.error('Failed to load levels and zones:', error)
    } finally {
      setLoading(false)
    }
  }

  // Filter levels and zones based on mode and direction
  const getRelevantLevels = () => {
    if (mode === 'target') {
      // For targets: longs want prices above, shorts want prices below
      // Filter out unrealistic targets (>50 pts away)
      // Sort from most extreme to least extreme
      return levels.filter(l => {
        const distance = Math.abs(l.price - livePrice)
        if (distance > 50) return false
        return direction === 'long' ? l.price > livePrice : l.price < livePrice
      }).sort((a, b) => direction === 'long' ? b.price - a.price : a.price - b.price)
    } else {
      // For stops: longs want prices below, shorts want prices above
      // Filter out unrealistic stops (>50 pts away)
      // Sort from most extreme to least extreme
      return levels.filter(l => {
        const distance = Math.abs(l.price - livePrice)
        if (distance > 50) return false
        return direction === 'long' ? l.price < livePrice : l.price > livePrice
      }).sort((a, b) => direction === 'long' ? a.price - b.price : b.price - a.price)
    }
  }

  const getRelevantZones = () => {
    if (mode === 'target') {
      // For targets: longs want supply zones above, shorts want demand zones below
      // Filter out unrealistic targets (>50 pts away)
      // Sort from most extreme to least extreme
      return zones.filter(z => {
        const relevantPrice = direction === 'long' ? z.bottom : z.top
        const distance = Math.abs(relevantPrice - livePrice)
        if (distance > 50) return false
        if (direction === 'long') {
          return z.direction === 'supply' && z.bottom > livePrice
        } else {
          return z.direction === 'demand' && z.top < livePrice
        }
      }).sort((a, b) => direction === 'long' ? b.bottom - a.bottom : a.top - b.top)
    } else {
      // For stops: longs want demand zones below, shorts want supply zones above
      // Filter out unrealistic stops (>50 pts away)
      // Sort from most extreme to least extreme
      return zones.filter(z => {
        const relevantPrice = direction === 'long' ? z.top : z.bottom
        const distance = Math.abs(relevantPrice - livePrice)
        if (distance > 50) return false
        if (direction === 'long') {
          return z.direction === 'demand' && z.top < livePrice
        } else {
          return z.direction === 'supply' && z.bottom > livePrice
        }
      }).sort((a, b) => direction === 'long' ? a.top - b.top : b.bottom - a.bottom)
    }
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
      await api.updateExitConditions(tradeId, newEnabled ? ['ema_exit'] : [])
      setEmaEnabled(newEnabled)
      onUpdate()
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

      if (mode === 'target') {
        await api.updatePriceProfitTarget(tradeId, price)
      } else {
        await api.updatePriceStopLoss(tradeId, price)
      }
      onUpdate()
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
      await api.updatePriceProfitTarget(tradeId, null)
      onUpdate()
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
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent className='max-w-3xl max-h-[85vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <DialogTitle className='text-xl'>
            {mode === 'target' ? 'Set Profit Target' : 'Set Stop Loss or Exit Condition'}
          </DialogTitle>
          <div className='text-sm text-muted-foreground mt-2'>
            Current Price: <span className='font-semibold'>${livePrice.toFixed(2)}</span>
          </div>
        </DialogHeader>

        <div className='flex-1 overflow-y-auto space-y-4'>
          {loading && (
            <div className='flex justify-center py-8'>
              <Loader2 className='h-6 w-6 animate-spin text-muted-foreground' />
            </div>
          )}

          {/* Levels Section */}
          {relevantLevels.length > 0 && (
            <div>
              <h3 className='text-sm font-semibold mb-3'>Levels ({relevantLevels.length})</h3>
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
                                : level.source}
                            </div>
                          </div>
                        </div>
                        <div className='text-right'>
                          <div className='font-semibold text-lg'>${level.price.toFixed(2)}</div>
                          <div
                            className={`text-xs ${
                              distance > 0 ? 'text-green-600' : 'text-red-600'
                            }`}
                          >
                            {distance > 0 ? '+' : ''}
                            {distance.toFixed(1)} pts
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
          )}

          {/* Zones Section */}
          {relevantZones.length > 0 && (
            <div>
              <h3 className='text-sm font-semibold mb-3'>Zones ({relevantZones.length})</h3>
              <div className='space-y-2'>
                {relevantZones.map((zone) => {
                  const relevantPrice = mode === 'target'
                    ? (direction === 'long' ? zone.bottom : zone.top)
                    : (direction === 'long' ? zone.top : zone.bottom)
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
                        <div
                          className={`text-xs ${distance > 0 ? 'text-green-600' : 'text-red-600'}`}
                        >
                          {distance > 0 ? '+' : ''}
                          {distance.toFixed(1)} pts
                        </div>
                      </div>
                    </button>
                  )
                })}
              </div>
            </div>
          )}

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

          {!loading && relevantLevels.length === 0 && relevantZones.length === 0 && (
            <div className='text-center text-muted-foreground py-8'>
              No relevant levels or zones available. Use custom price entry below.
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
