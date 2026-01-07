import { useState, useEffect } from 'react'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { api } from '@/api/client'
import type { Level } from '@/api/types'
import type { Zone } from '@/api/types'
import { Check } from 'lucide-react'

interface SPXTargetStopEditorProps {
  isOpen: boolean
  onClose: () => void
  tradeId: string
  currentPrice: number
  optionType: 'call' | 'put'
  currentTarget?: number | null
  currentStop?: number | null
  initialMode?: 'target' | 'stop'
  onUpdate: () => void
  entryOptionPrice: number
  isOption?: boolean  // Whether this is an option trade (default true for backwards compatibility)
}

export function SPXTargetStopEditor({
  isOpen,
  onClose,
  tradeId,
  currentPrice,
  optionType,
  currentTarget,
  currentStop,
  initialMode = 'target',
  onUpdate,
  entryOptionPrice,
  isOption = true
}: SPXTargetStopEditorProps) {
  const [mode, setMode] = useState<'target' | 'stop'>(initialMode)
  const [priceMode, setPriceMode] = useState<'spx' | 'option'>('spx')
  const [optionInputMode, setOptionInputMode] = useState<'percentage' | 'price'>('percentage')
  const [selectedValue, setSelectedValue] = useState<number | null>(null)
  const [customPrice, setCustomPrice] = useState('')
  const [optionPrice, setOptionPrice] = useState('')
  const [optionPercentage, setOptionPercentage] = useState('')
  const [levels, setLevels] = useState<Level[]>([])
  const [zones, setZones] = useState<Zone[]>([])
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [livePrice, setLivePrice] = useState<number>(currentPrice)

  // Load levels and zones
  useEffect(() => {
    if (isOpen) {
      setMode(initialMode)
      setPriceMode('spx') // Always SPX for non-options, default for options
      setOptionInputMode('percentage')
      loadData()
      setSelectedValue(null)
      setCustomPrice('')
      setOptionPrice('')
      setOptionPercentage('')
    }
  }, [isOpen, initialMode, isOption])

  // Reload data when mode changes
  useEffect(() => {
    if (isOpen) {
      setSelectedValue(null)
      setCustomPrice('')
      setOptionPrice('')
      setOptionPercentage('')
    }
  }, [mode])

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
        api.getLevels(),
        api.getZones()
      ])
      setLevels(levelsData)
      setZones(zonesData)
    } catch (error) {
      console.error('Failed to load levels and zones:', error)
    } finally {
      setLoading(false)
    }
  }

  // Filter levels and zones based on mode and option type
  const getRelevantLevels = () => {
    if (mode === 'target') {
      // For targets: calls want prices above, puts want prices below
      // Filter out unrealistic targets (>50 pts away)
      // Sort from most extreme to least extreme
      return levels.filter(l => {
        const distance = Math.abs(l.price - livePrice)
        if (distance > 50) return false
        return optionType === 'call' ? l.price > livePrice : l.price < livePrice
      }).sort((a, b) => optionType === 'call' ? b.price - a.price : a.price - b.price)
    } else {
      // For stops: calls want prices below, puts want prices above
      // Filter out unrealistic stops (>50 pts away)
      // Sort from most extreme to least extreme
      return levels.filter(l => {
        const distance = Math.abs(l.price - livePrice)
        if (distance > 50) return false
        return optionType === 'call' ? l.price < livePrice : l.price > livePrice
      }).sort((a, b) => optionType === 'call' ? a.price - b.price : b.price - a.price)
    }
  }

  const getRelevantZones = () => {
    if (mode === 'target') {
      // For targets: calls want supply zones above, puts want demand zones below
      // Filter out unrealistic targets (>50 pts away)
      // Sort from most extreme to least extreme
      return zones.filter(z => {
        const relevantPrice = optionType === 'call' ? z.bottom : z.top
        const distance = Math.abs(relevantPrice - livePrice)
        if (distance > 50) return false
        if (optionType === 'call') {
          return z.direction === 'supply' && z.bottom > livePrice
        } else {
          return z.direction === 'demand' && z.top < livePrice
        }
      }).sort((a, b) => optionType === 'call' ? b.bottom - a.bottom : a.top - b.top)
    } else {
      // For stops: calls want demand zones below, puts want supply zones above
      // Filter out unrealistic stops (>50 pts away)
      // Sort from most extreme to least extreme
      return zones.filter(z => {
        const relevantPrice = optionType === 'call' ? z.top : z.bottom
        const distance = Math.abs(relevantPrice - livePrice)
        if (distance > 50) return false
        if (optionType === 'call') {
          return z.direction === 'demand' && z.top < livePrice
        } else {
          return z.direction === 'supply' && z.bottom > livePrice
        }
      }).sort((a, b) => optionType === 'call' ? a.top - b.top : b.bottom - a.bottom)
    }
  }

  const relevantLevels = getRelevantLevels()
  const relevantZones = getRelevantZones()

  const validatePrice = (price: number): string | null => {
    if (mode === 'target') {
      // For targets: calls want prices above, puts want prices below
      if (optionType === 'call' && price <= livePrice) {
        return `Target must be above current price ($${livePrice.toFixed(2)})`
      }
      if (optionType === 'put' && price >= livePrice) {
        return `Target must be below current price ($${livePrice.toFixed(2)})`
      }
    } else {
      // For stops: calls want prices below, puts want prices above
      if (optionType === 'call' && price >= livePrice) {
        return `Stop must be below current price ($${livePrice.toFixed(2)})`
      }
      if (optionType === 'put' && price <= livePrice) {
        return `Stop must be above current price ($${livePrice.toFixed(2)})`
      }
    }
    return null
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      if (priceMode === 'spx') {
        // SPX price mode
        let price: number | null = selectedValue
        if (price === null) return

        const validationError = validatePrice(price)
        if (validationError) {
          alert(validationError)
          return
        }

        if (mode === 'target') {
          await api.updateSPXProfitTarget(tradeId, price)
        } else {
          await api.updateSPXStopLoss(tradeId, price)
        }
      } else {
        // Option price mode
        if (optionInputMode === 'percentage') {
          // User entered percentage directly - use % API
          const percentage = parseFloat(optionPercentage)
          if (isNaN(percentage)) {
            alert('Please enter a valid percentage')
            return
          }

          if (mode === 'target') {
            // Clear SPX target and set option % target
            await api.updateSPXProfitTarget(tradeId, null)
            await api.updateProfitTarget(tradeId, percentage)
          } else {
            // Clear SPX stop and set option % stop
            await api.updateSPXStopLoss(tradeId, null)
            await api.updateStopLoss(tradeId, percentage, percentage < 0 ? 'lowered' : 'raised')
          }
        } else {
          // User entered specific price - use option price API (NEW!)
          const price = parseFloat(optionPrice)
          if (isNaN(price) || price <= 0) {
            alert('Please enter a valid option price')
            return
          }

          if (mode === 'target') {
            // Set option price target
            await api.updateOptionPriceTarget(tradeId, price)
          } else {
            // Set option price stop
            await api.updateOptionPriceStop(tradeId, price)
          }
        }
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
      await api.updateSPXProfitTarget(tradeId, null)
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
      <DialogContent className="max-w-3xl max-h-[85vh] overflow-hidden flex flex-col">
        <DialogHeader>
          <DialogTitle className="text-xl">
            {mode === 'target' ? 'Set Profit Target' : 'Set Stop Loss'}
          </DialogTitle>
          <div className="text-sm text-muted-foreground mt-2">
            Latest SPX Price: <span className="font-semibold">${livePrice.toFixed(2)}</span>
          </div>
        </DialogHeader>

        {/* Price Mode Toggle - only for options */}
        {isOption && (
          <div className="flex gap-2 mb-4">
            <button
              onClick={() => setPriceMode('spx')}
              className={`flex-1 px-4 py-2 rounded-lg border-2 transition-all font-medium ${
                priceMode === 'spx'
                  ? 'border-blue-500 bg-blue-500 text-white'
                  : 'border-border hover:bg-muted/50'
              }`}
            >
              SPX Price Level
            </button>
            <button
              onClick={() => setPriceMode('option')}
              className={`flex-1 px-4 py-2 rounded-lg border-2 transition-all font-medium ${
                priceMode === 'option'
                  ? 'border-blue-500 bg-blue-500 text-white'
                  : 'border-border hover:bg-muted/50'
              }`}
            >
              Set Option Price
            </button>
          </div>
        )}

        <div className="flex-1 overflow-y-auto space-y-4">

          {/* Option Price Mode */}
          {priceMode === 'option' && (
            <div className="space-y-4">
              {/* Option Input Mode Toggle */}
              <div className="flex gap-2">
                <button
                  onClick={() => setOptionInputMode('percentage')}
                  className={`flex-1 px-3 py-2 rounded border-2 transition-all text-sm font-medium ${
                    optionInputMode === 'percentage'
                      ? 'border-blue-500 bg-blue-500 text-white'
                      : 'border-border hover:bg-muted/50'
                  }`}
                >
                  By Percentage
                </button>
                <button
                  onClick={() => setOptionInputMode('price')}
                  className={`flex-1 px-3 py-2 rounded border-2 transition-all text-sm font-medium ${
                    optionInputMode === 'price'
                      ? 'border-blue-500 bg-blue-500 text-white'
                      : 'border-border hover:bg-muted/50'
                  }`}
                >
                  By Price
                </button>
              </div>

              {/* Percentage Input */}
              {optionInputMode === 'percentage' && (
                <div className="border rounded-lg p-4 bg-card">
                  <label className="text-sm font-semibold mb-2 block">
                    Option {mode === 'target' ? 'Profit Target' : 'Stop Loss'} (%)
                  </label>
                  <div className="text-xs text-muted-foreground mb-3">
                    Entry price: ${entryOptionPrice.toFixed(2)}
                  </div>
                  <div className="flex gap-2 items-center">
                    <input
                      type="number"
                      step="1"
                      value={optionPercentage}
                      onChange={(e) => setOptionPercentage(e.target.value)}
                      placeholder={mode === 'target' ? 'e.g., 50' : 'e.g., 30'}
                      className="flex-1 px-3 py-2 border border-border rounded-md bg-background text-lg"
                      autoFocus
                    />
                    <span className="text-lg">%</span>
                  </div>
                  {optionPercentage && !isNaN(parseFloat(optionPercentage)) && (
                    <div className="mt-3 text-sm space-y-1">
                      <div className="flex justify-between">
                        <span className="text-muted-foreground">
                          {mode === 'target' ? 'Target price:' : 'Stop price:'}
                        </span>
                        <span className="font-medium">
                          ${mode === 'target'
                            ? (entryOptionPrice * (1 + parseFloat(optionPercentage) / 100)).toFixed(2)
                            : (entryOptionPrice * (1 - parseFloat(optionPercentage) / 100)).toFixed(2)
                          }
                        </span>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* Price Input */}
              {optionInputMode === 'price' && (
                <div className="border rounded-lg p-4 bg-card">
                  <label className="text-sm font-semibold mb-2 block">
                    Option {mode === 'target' ? 'Target' : 'Stop'} Price
                  </label>
                  <div className="text-xs text-muted-foreground mb-3">
                    Entry price: ${entryOptionPrice.toFixed(2)}
                  </div>
                  <div className="flex gap-2 items-center">
                    <span className="text-lg">$</span>
                    <input
                      type="number"
                      step="0.01"
                      value={optionPrice}
                      onChange={(e) => setOptionPrice(e.target.value)}
                      placeholder={mode === 'target' ? `e.g., ${(entryOptionPrice * 1.5).toFixed(2)}` : `e.g., ${(entryOptionPrice * 0.7).toFixed(2)}`}
                      className="flex-1 px-3 py-2 border border-border rounded-md bg-background text-lg"
                      autoFocus
                    />
                  </div>
                  {optionPrice && !isNaN(parseFloat(optionPrice)) && (
                    <div className="mt-3 text-sm">
                      <div className="flex justify-between">
                        <span className="text-muted-foreground">Change:</span>
                        <span className={parseFloat(optionPrice) > entryOptionPrice ? 'text-green-500' : 'text-red-500'}>
                          {parseFloat(optionPrice) > entryOptionPrice ? '+' : ''}
                          {mode === 'target'
                            ? (((parseFloat(optionPrice) - entryOptionPrice) / entryOptionPrice) * 100).toFixed(1)
                            : (((entryOptionPrice - parseFloat(optionPrice)) / entryOptionPrice) * 100).toFixed(1)
                          }%
                        </span>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* SPX Price Mode - Levels Section */}
          {priceMode === 'spx' && relevantLevels.length > 0 && (
            <div>
              <h3 className="text-sm font-semibold mb-3">Levels ({relevantLevels.length})</h3>
              <div className="space-y-2 max-h-[360px] overflow-y-auto">
                {relevantLevels.slice(0, 6).map((level) => {
                  const isSelected = selectedValue === level.price
                  const distance = level.price - livePrice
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
                      <div className="flex items-center gap-3">
                        {isSelected && <Check size={18} className="text-primary" />}
                        <div className="text-left">
                          <div className="font-medium">{level.display_name || level.name}</div>
                          <div className="text-xs text-muted-foreground">{level.source}</div>
                        </div>
                      </div>
                      <div className="text-right">
                        <div className="font-semibold text-lg">${level.price.toFixed(2)}</div>
                        <div className={`text-xs ${distance > 0 ? 'text-green-600' : 'text-red-600'}`}>
                          {distance > 0 ? '+' : ''}{distance.toFixed(1)} pts
                        </div>
                      </div>
                    </button>
                  )
                })}
              </div>
            </div>
          )}

          {/* SPX Price Mode - Zones Section */}
          {priceMode === 'spx' && relevantZones.length > 0 && (
            <div>
              <h3 className="text-sm font-semibold mb-3">Zones ({relevantZones.length})</h3>
              <div className="space-y-2 max-h-[360px] overflow-y-auto">
                {relevantZones.slice(0, 6).map((zone) => {
                  const relevantPrice = mode === 'target'
                    ? (optionType === 'call' ? zone.bottom : zone.top)
                    : (optionType === 'call' ? zone.top : zone.bottom)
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
                      <div className="flex items-center gap-3">
                        {isSelected && <Check size={18} className="text-primary" />}
                        <div className="text-left">
                          <div className="font-medium capitalize">{zone.direction} Zone</div>
                          <div className="text-xs text-muted-foreground">
                            ${zone.top.toFixed(2)} - ${zone.bottom.toFixed(2)}
                          </div>
                        </div>
                      </div>
                      <div className="text-right">
                        <div className="font-semibold text-lg">${relevantPrice.toFixed(2)}</div>
                        <div className={`text-xs ${distance > 0 ? 'text-green-600' : 'text-red-600'}`}>
                          {distance > 0 ? '+' : ''}{distance.toFixed(1)} pts
                        </div>
                      </div>
                    </button>
                  )
                })}
              </div>
            </div>
          )}

          {/* SPX Price Mode - Custom Price Entry */}
          {priceMode === 'spx' && (
            <div className="border rounded-lg p-4 bg-card">
              <label className="text-sm font-semibold mb-2 block">Custom SPX {mode === 'target' ? 'Target' : 'Stop'}</label>
              <div className="flex gap-2 items-center">
                <input
                  type="number"
                  step="0.25"
                  value={customPrice}
                  onChange={(e) => setCustomPrice(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && handleCustomSubmit()}
                  className="w-32 px-3 py-2 border border-border rounded-md bg-background"
                />
                <Button
                  onClick={handleCustomSubmit}
                  disabled={!customPrice}
                  className="h-10 bg-blue-500 hover:bg-blue-600 text-white"
                >
                  Use
                </Button>
              </div>
              {selectedValue !== null && customPrice && parseFloat(customPrice) === selectedValue && (
                <div className="mt-2 text-sm text-green-600 flex items-center gap-1">
                  <Check size={16} /> Selected: ${selectedValue.toFixed(2)}
                </div>
              )}
            </div>
          )}

          {loading && priceMode === 'spx' && (
            <div className="text-center text-muted-foreground py-8">Loading levels and zones...</div>
          )}

          {priceMode === 'spx' && !loading && relevantLevels.length === 0 && relevantZones.length === 0 && (
            <div className="text-center text-muted-foreground py-8">
              No relevant levels or zones available. Use custom price entry below.
            </div>
          )}
        </div>

        {/* Actions */}
        <div className="flex gap-2 pt-4 border-t mt-4">
          {mode === 'target' && currentTarget && (
            <Button
              variant="outline"
              onClick={handleRemoveTarget}
              disabled={saving}
              className="text-red-500 hover:text-red-600"
            >
              Remove Target
            </Button>
          )}
          <div className="flex-1" />
          <Button variant="outline" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button
            onClick={handleSave}
            disabled={saving || (priceMode === 'spx' ? selectedValue === null : (optionInputMode === 'percentage' ? !optionPercentage : !optionPrice))}
          >
            {saving ? 'Saving...' : `Set ${mode === 'target' ? 'Target' : 'Stop'}`}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
