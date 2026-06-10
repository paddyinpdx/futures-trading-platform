import { api } from '@/api/client'
import type { Level } from '@/api/types'
import type { Zone } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { formatFvgLevelName } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import { AlertTriangle, Loader2, X } from 'lucide-react'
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

/** Maximum take-profit targets per trade (UI cap matching the backend invariant in
 *  routers/trading.py). Counts level-targets + an optional remainder target — the
 *  total array length sent to the backend must not exceed this. */
const MAX_TARGETS = 2

/** Default custom stop distance (points) seeded when opening the stop editor for a
 *  new manual position — placed in the loss direction (below entry for longs, above
 *  for shorts). Operator can override; an already-set stop takes precedence. */
const DEFAULT_STOP_OFFSET_PTS: Record<string, number> = { MNQ: 130, MES: 50 }
const defaultStopOffsetPts = (ticker: string): number => DEFAULT_STOP_OFFSET_PTS[ticker] ?? 130

/** Badge colors for TP target numbers (1-indexed) */
const TARGET_COLORS = ['#22c55e', '#3b82f6', '#f59e0b'] as const
const CLUSTER_COLORS = ['#f59e0b', '#3b82f6', '#a855f7', '#14b8a6', '#f97316', '#ec4899']

/** Returns which edge of a zone is nearest to the reference price */
function nearestZoneEdge(
  zone: { top: number; bottom: number },
  refPrice: number,
): { edge: 'top' | 'bottom'; price: number } {
  const nearTop = Math.abs(zone.top - refPrice) < Math.abs(zone.bottom - refPrice)
  return nearTop ? { edge: 'top', price: zone.top } : { edge: 'bottom', price: zone.bottom }
}

/** Assign sequential group indices to clusters in a boolean adjacency array */
function assignClusterGroups(clustersWithNext: boolean[], startGroup = -1): number[] {
  const groups: number[] = []
  let group = startGroup
  for (let i = 0; i < clustersWithNext.length; i++) {
    const withPrev = i > 0 && clustersWithNext[i - 1]
    const withNext = clustersWithNext[i]
    if (withNext && !withPrev) group++
    groups.push(withPrev || withNext ? group : -1)
  }
  return groups
}

function SelectionDot({ size = 20 }: { size?: number }) {
  return (
    <span
      className='inline-flex items-center justify-center rounded-full shrink-0'
      style={{
        backgroundColor: '#22c55e',
        width: size,
        height: size,
      }}
    />
  )
}

function SelectionDotSlot({ selected }: { selected: boolean }) {
  return (
    <span className='inline-flex shrink-0' style={{ width: 20, height: 20 }}>
      {selected && <SelectionDot />}
    </span>
  )
}

function TargetBadge({ number, size = 20 }: { number: number; size?: number }) {
  const color = TARGET_COLORS[number - 1] ?? TARGET_COLORS[0]
  return (
    <span
      className='inline-flex items-center justify-center rounded-full text-white font-bold shrink-0'
      style={{
        backgroundColor: color,
        width: size,
        height: size,
        fontSize: size * 0.55,
        lineHeight: 1,
      }}
    >
      {number}
    </span>
  )
}

/** Distribute contracts using ceil-then-reduce (mirrors backend _key_level_tp.py) */
function distributeContracts(
  totalQty: number,
  distribution: number[],
  numTargets: number,
): number[] {
  if (numTargets <= 0 || totalQty <= 0) return []
  // The profile distribution is sized for its own max_targets (the DEFAULT
  // profile is [100], one KL target). When the operator manually selects more
  // targets than the distribution covers, an even split keeps every target
  // funded — otherwise the uncovered targets get 0 contracts, the backend
  // drops them as non-real, and re-pads those slots with placeholders.
  const pcts = distribution.length >= numTargets
    ? distribution.slice(0, numTargets)
    : Array.from({ length: numTargets }, () => 100 / numTargets)
  const result = pcts.map(p => Math.ceil((p / 100) * totalQty))
  while (result.reduce((a, b) => a + b, 0) > totalQty) {
    const maxIdx = result.indexOf(Math.max(...result))
    result[maxIdx] -= 1
  }
  return result.filter(q => q > 0)
}

interface SelectedTarget {
  price: number
  level: string // level name, 'fvg_bull'/'fvg_bear', or 'custom'
  displayName: string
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
  entryPrice?: number
  remainingQuantity?: number
  initialQuantity?: number
  onUpdate?: () => void
  /** When provided, returns the exit config instead of calling trade APIs */
  onSelect?: (
    config: {
      targets?: {
        points: number
        quantity: number
        level?: string
        price?: number
        displayName?: string
      }[]
      stopPrice?: number
      stopLevel?: string
      stopDisplayName?: string
    } | null,
  ) => void
  /** Pre-populate target editor with existing take-profit targets */
  initialTargets?: {
    points: number
    quantity: number
    level?: string
    price?: number
    displayName?: string
  }[]
  /** Reprice mode: edit only this slot's TP price on an open trade. The slot's
   *  quantity is fixed by its native bracket, so no quantity/add/remove UI is
   *  shown. Index is into `initialTargets` (the trade's still-working slots). */
  repriceSlotIndex?: number
}

export function PriceTargetEditor({
  isOpen,
  onClose,
  tradeId,
  ticker,
  currentPrice,
  direction,
  currentStop,
  initialMode = 'target',
  entryPrice,
  remainingQuantity,
  initialQuantity,
  onUpdate,
  onSelect,
  initialTargets,
  repriceSlotIndex,
}: PriceTargetEditorProps) {
  const [mode, setMode] = useState<'target' | 'stop'>(initialMode)
  // Stop mode still uses single-select; track source to avoid dual green dots
  const [selectedValue, setSelectedValue] = useState<number | null>(null)
  const [selectedSource, setSelectedSource] = useState<'level' | 'custom' | null>(null)
  const [customPrice, setCustomPrice] = useState('')
  const [levels, setLevels] = useState<Level[]>([])
  const [zones, setZones] = useState<Zone[]>([])
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [livePrice, setLivePrice] = useState<number>(currentPrice)
  const [openPrice, setOpenPrice] = useState<number>(currentPrice)
  const levelsScrollRef = useRef<HTMLDivElement>(null)
  const [levelsCanScroll, setLevelsCanScroll] = useState(false)
  const zonesScrollRef = useRef<HTMLDivElement>(null)
  const [zonesCanScroll, setZonesCanScroll] = useState(false)

  // Multi-select state for target mode
  const [selections, setSelections] = useState<SelectedTarget[]>([])
  const [customSelected, setCustomSelected] = useState(false)
  const [quantities, setQuantities] = useState<number[]>([])
  const [distribution, setDistribution] = useState<number[]>([100])
  const [remainderEnabled, setRemainderEnabled] = useState(false)
  const [remainderQty, setRemainderQty] = useState(1)
  const [remainderPts, setRemainderPts] = useState(40)

  const posQty = remainingQuantity ?? initialQuantity ?? 1

  // Reprice = editing one existing bracket's TP price on an open trade. Its
  // quantity is locked by the bracket, so it uses the single-select flow (shared
  // with stop mode) and skips the multi-select / quantity / remainder UI.
  const isReprice = repriceSlotIndex != null && repriceSlotIndex >= 0
  const singleSelect = mode === 'stop' || isReprice
  const repriceSlot = isReprice ? initialTargets?.[repriceSlotIndex] : undefined
  const repriceQty = repriceSlot?.quantity ?? posQty

  const checkLevelsScroll = useCallback(() => {
    const el = levelsScrollRef.current
    if (!el) return
    setLevelsCanScroll(el.scrollHeight - el.scrollTop - el.clientHeight > 8)
  }, [])

  const checkZonesScroll = useCallback(() => {
    const el = zonesScrollRef.current
    if (!el) return
    setZonesCanScroll(el.scrollHeight - el.scrollTop - el.clientHeight > 8)
  }, [])

  /** Sort selections by proximity (nearest to entry first for trade direction) */
  const sortSelections = useCallback((sels: SelectedTarget[]): SelectedTarget[] => {
    if (sels.length <= 1) return sels
    const entry = entryPrice ?? openPrice
    return [...sels].sort((a, b) => {
      const distA = Math.abs(a.price - entry)
      const distB = Math.abs(b.price - entry)
      return distA - distB
    })
  }, [entryPrice, openPrice])

  /** Get the target number (1-based) for a given level/price in current selections */
  const getTargetNumber = useCallback((level: string, price: number): number | null => {
    const sorted = sortSelections(selections)
    const idx = sorted.findIndex(s => s.level === level && s.price === price)
    return idx >= 0 ? idx + 1 : null
  }, [selections, sortSelections])

  /** Recalculate quantities when selections change */
  const recalcQuantities = useCallback((sels: SelectedTarget[], dist: number[]) => {
    if (sels.length === 0) {
      setQuantities([])
      return
    }
    const distributed = distributeContracts(posQty, dist, sels.length)
    setQuantities(distributed)
  }, [posQty])

  // Load levels, zones, and profile on open
  useEffect(() => {
    if (isOpen) {
      const storePrice = useSystemStore.getState().tickerPrices[ticker]?.current
      const effectivePrice = currentPrice || storePrice || 0
      setOpenPrice(effectivePrice)
      setLivePrice(effectivePrice)
      setMode(initialMode)
      loadData(effectivePrice)
      // Stop editor seeding: an already-set stop wins; otherwise a new manual
      // position (no tradeId) gets a default custom stop DEFAULT_STOP_OFFSET_PTS
      // in the loss direction from entry. Editing an existing trade's stop with
      // none set falls through to empty.
      if (initialMode === 'stop' && currentStop) {
        setSelectedValue(currentStop)
        setSelectedSource('custom')
        setCustomPrice(String(currentStop))
      } else if (initialMode === 'stop' && !tradeId && effectivePrice > 0) {
        const offset = defaultStopOffsetPts(ticker)
        const defaultStop = direction === 'long'
          ? effectivePrice - offset
          : effectivePrice + offset
        setSelectedValue(defaultStop)
        setSelectedSource('custom')
        setCustomPrice(defaultStop.toFixed(2))
      } else {
        setSelectedValue(null)
        setSelectedSource(null)
        setCustomPrice('')
      }
      // Reset multi-select state — will be populated after data loads
      setSelections([])
      setCustomSelected(false)
      setQuantities([])
      setRemainderEnabled(false)
      setRemainderQty(1)
      setRemainderPts(40)
    }
  }, [isOpen, initialMode]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    checkLevelsScroll()
  }, [levels, checkLevelsScroll])

  useEffect(() => {
    checkZonesScroll()
  }, [zones, checkZonesScroll])

  // Reload data when mode changes (but not on initial open)
  const initialOpenRef = useRef(false)
  useEffect(() => {
    if (isOpen) {
      if (initialOpenRef.current) {
        // Mode changed after dialog was already open — reset selection
        setSelectedValue(null)
        setCustomPrice('')
        setSelections([])
        setCustomSelected(false)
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

    fetchLivePrice()
    const interval = setInterval(fetchLivePrice, 5000)
    return () => clearInterval(interval)
  }, [isOpen, tradeId, ticker])

  const loadData = async (effectivePrice?: number) => {
    setLoading(true)
    try {
      const needsPrice = !openPrice && !useSystemStore.getState().tickerPrices[ticker]?.current
      const globalDate = useSystemStore.getState().globalDate
      const [levelsData, zonesData, priceData, profileData] = await Promise.all([
        api.getLevels(ticker, globalDate),
        api.getZones(ticker),
        needsPrice ? api.getTickerPrice(ticker).catch(() => null) : null,
        api.getActiveProfile().catch(() => null),
      ])
      setLevels(levelsData)
      setZones(zonesData)
      if (priceData?.price) {
        setOpenPrice(priceData.price)
        setLivePrice(priceData.price)
      }

      // Extract profile distribution and remainder defaults
      const fvgrev = profileData?.settings?.qualification?.alert_types?.fvgrev
      const fvgrevExit = typeof fvgrev === 'object' && fvgrev !== null
        ? fvgrev.exit_settings
        : undefined
      const klSettings = fvgrevExit?.take_profit?.key_level
      const remSettings = fvgrevExit?.take_profit?.remainder
      const dist = klSettings?.distribution ?? [100]
      setDistribution(dist)
      if (remSettings?.points) {
        setRemainderPts(Math.floor(remSettings.points))
      }

      // Hydrate from initialTargets if editing existing trade
      if (!isReprice && initialTargets && initialTargets.length > 0 && initialMode === 'target') {
        const entry = entryPrice ?? effectivePrice ?? openPrice
        const hydratedSelections: SelectedTarget[] = []
        const hydratedQtys: number[] = []
        let hasRemainder = false

        for (const t of initialTargets) {
          const computedPrice = direction === 'long' ? entry + t.points : entry - t.points
          const fallbackPrice = Math.round(computedPrice * 100) / 100
          const level = t.level ?? 'custom'

          // Synthetic bracket-padding slot — not user-configurable. Skipping
          // here prevents the editor from re-submitting it as a real target
          // (which would cause the backend to pad another placeholder, leaving
          // duplicate +1500 entries in exit_settings.targets).
          if (level === 'placeholder') continue

          if (level === 'remainder') {
            hasRemainder = true
            setRemainderEnabled(true)
            setRemainderQty(t.quantity)
            setRemainderPts(Math.floor(t.points))
            continue
          }

          // Match to actual fetched data so prices align exactly with card rendering
          let displayName = level
          let price = fallbackPrice
          if (level === 'custom') {
            displayName = 'Custom'
          } else {
            const matchedLevel = levelsData.find(l => l.name === level)
            if (matchedLevel) {
              displayName = matchedLevel.display_name || matchedLevel.name
              price = matchedLevel.price // Use exact price from API
            } else if (level.startsWith('fvg_')) {
              // Backend stores zone levels as fvg_{direction}_{edge}
              // e.g. "fvg_demand_top" or "fvg_supply_bottom"
              const fvgParts = level.slice(4).split('_') // ["demand","top"] or ["demand"]
              const zoneDir = fvgParts[0] // "demand" or "supply"
              const edge = fvgParts[1] as 'top' | 'bottom' | undefined
              displayName = formatFvgLevelName(level)
              // Match zone card by direction name
              const matchedZone = zonesData.find(z => z.direction === zoneDir)
              if (matchedZone) {
                // Use the specific edge if known, otherwise nearest
                if (edge === 'top') {
                  price = matchedZone.top
                } else if (edge === 'bottom') {
                  price = matchedZone.bottom
                } else {
                  const ep = effectivePrice ?? openPrice
                  price = Math.abs(matchedZone.top - ep) < Math.abs(matchedZone.bottom - ep)
                    ? matchedZone.top
                    : matchedZone.bottom
                }
                // Normalize level to match zone card key (fvg_{direction}_{edge})
                const normalizedEdge = edge ?? (price === matchedZone.top ? 'top' : 'bottom')
                hydratedSelections.push({
                  price,
                  level: `fvg_${zoneDir}_${normalizedEdge}`,
                  displayName,
                })
                hydratedQtys.push(t.quantity)
                continue
              }
            }
          }

          hydratedSelections.push({ price, level, displayName })
          hydratedQtys.push(t.quantity)
        }

        if (hydratedSelections.length > 0) {
          // Sort by proximity
          const entry2 = entryPrice ?? effectivePrice ?? openPrice
          const sorted = [...hydratedSelections].sort((a, b) =>
            Math.abs(a.price - entry2) - Math.abs(b.price - entry2)
          )
          // Reorder qtys to match sorted order
          const sortedQtys = sorted.map(s => {
            const origIdx = hydratedSelections.indexOf(s)
            return hydratedQtys[origIdx]
          })
          setSelections(sorted)
          setQuantities(sortedQtys)
          // Check if any is custom
          setCustomSelected(sorted.some(s => s.level === 'custom'))
          if (sorted.some(s => s.level === 'custom')) {
            const customSel = sorted.find(s => s.level === 'custom')
            if (customSel) setCustomPrice(String(customSel.price))
          }
        }
        if (!hasRemainder) {
          setRemainderEnabled(false)
        }
      } else if (onSelect && initialMode === 'target' && profileData?.name) {
        // Preview mode: pre-populate with resolver suggestions for new trades
        const entry = entryPrice ?? effectivePrice ?? openPrice
        if (entry > 0) {
          try {
            const preview = await api.previewTPTargets(profileData.name, direction, entry)
            if (preview.targets.length > 0) {
              const previewSelections: SelectedTarget[] = []
              const previewQtys: number[] = []

              for (const t of preview.targets) {
                let displayName = t.level_name
                let price = t.target_price

                // Match to fetched levels/zones for display name and exact price
                const matchedLevel = levelsData.find(l => l.name === t.level_name)
                if (matchedLevel) {
                  displayName = matchedLevel.display_name || matchedLevel.name
                  price = matchedLevel.price
                } else if (t.level_name.startsWith('fvg_')) {
                  const zoneDir = t.level_name.slice(4).split('_')[0]
                  displayName = formatFvgLevelName(t.level_name)
                  const matchedZone = zonesData.find(z => z.direction === zoneDir)
                  if (matchedZone) {
                    // Use the edge nearest to entry
                    price = Math.abs(matchedZone.top - entry) < Math.abs(matchedZone.bottom - entry)
                      ? matchedZone.top
                      : matchedZone.bottom
                  }
                }

                previewSelections.push({ price, level: t.level_name, displayName })
                previewQtys.push(t.quantity)
              }

              setSelections(previewSelections)
              setQuantities(previewQtys)
            }

            // Pre-populate remainder from preview
            if (preview.remainder) {
              setRemainderEnabled(true)
              setRemainderQty(preview.remainder.quantity)
              setRemainderPts(Math.floor(preview.remainder.points))
            }
          } catch {
            // Preview failed — fall through to empty state (user selects manually)
          }
        }
      } else if (isReprice && repriceSlot && repriceSlot.level !== 'placeholder') {
        // Preselect the slot's current TP so the operator sees where it sits.
        const entry = entryPrice ?? effectivePrice ?? openPrice
        const lvl = repriceSlot.level ?? 'custom'
        let price = repriceSlot.price
          ?? Math.round(
              (direction === 'long' ? entry + repriceSlot.points : entry - repriceSlot.points)
                * 100,
            ) / 100
        let source: 'level' | 'custom' = 'custom'
        if (lvl !== 'custom') {
          const matchedLevel = levelsData.find(l => l.name === lvl)
          if (matchedLevel) {
            price = matchedLevel.price
            source = 'level'
          } else if (lvl.startsWith('fvg_')) {
            source = 'level'
          }
        }
        setSelectedValue(price)
        setSelectedSource(source)
        setCustomPrice(String(price))
      }
    } catch (error) {
      console.error('Failed to load levels and zones:', error)
    } finally {
      setLoading(false)
    }
  }

  // Show nearby levels filtered by direction
  const maxDistance = openPrice > 0 ? Math.round(openPrice * 0.02) : 9999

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
    const INTRADAY_MA_PATTERN = /^\d+m\d+/i
    const editPrices = initialTargetPrices.current
    return levels.filter(l => {
      if (l.name === 'prior_rth_close') return false
      if (INTRADAY_MA_PATTERN.test(l.name)) return false
      const rounded = Math.round(l.price * 100) / 100
      if (initialMode === 'target' && editPrices.size > 0 && editPrices.has(rounded)) return true
      const distance = Math.abs(l.price - openPrice)
      if (distance > maxDistance) return false
      if (initialMode === 'stop') {
        return direction === 'long' ? l.price < openPrice : l.price > openPrice
      }
      return direction === 'long' ? l.price > openPrice : l.price < openPrice
    }).sort((a, b) => b.price - a.price)
  }

  const getRelevantZones = () => {
    return zones.filter(z => {
      const midpoint = (z.top + z.bottom) / 2
      const distance = Math.abs(midpoint - openPrice)
      if (distance > maxDistance) return false
      const { price: rp } = nearestZoneEdge(z, openPrice)
      if (initialMode === 'stop') {
        return direction === 'long' ? rp < openPrice : rp > openPrice
      }
      return direction === 'long' ? rp > openPrice : rp < openPrice
    }).sort((a, b) => {
      const aPrice = nearestZoneEdge(a, openPrice).price
      const bPrice = nearestZoneEdge(b, openPrice).price
      return Math.abs(aPrice - openPrice) - Math.abs(bPrice - openPrice)
    })
  }

  const relevantLevels = getRelevantLevels()
  const relevantZones = getRelevantZones()

  const validatePrice = (price: number): string | null => {
    if (mode === 'target') {
      if (direction === 'long' && price <= livePrice) {
        return `Target must be above current price ($${livePrice.toFixed(2)})`
      }
      if (direction === 'short' && price >= livePrice) {
        return `Target must be below current price ($${livePrice.toFixed(2)})`
      }
    } else {
      if (direction === 'long' && price >= livePrice) {
        return `Stop must be below current price ($${livePrice.toFixed(2)})`
      }
      if (direction === 'short' && price <= livePrice) {
        return `Stop must be above current price ($${livePrice.toFixed(2)})`
      }
    }
    return null
  }

  /** Toggle a level/zone selection in target mode */
  const toggleSelection = (price: number, level: string, displayName: string) => {
    const validationError = validatePrice(price)
    if (validationError) {
      alert(validationError)
      return
    }

    setSelections(prev => {
      const existing = prev.findIndex(s => s.level === level && s.price === price)
      let next: SelectedTarget[]
      if (existing >= 0) {
        // Deselect
        next = prev.filter((_, i) => i !== existing)
      } else if (prev.length >= MAX_TARGETS) {
        return prev
      } else {
        // Add and sort
        next = sortSelections([...prev, { price, level, displayName }])
      }
      // Recalc quantities for new selection count
      recalcQuantities(next, distribution)
      return next
    })
  }

  /** Toggle custom target selection */
  const toggleCustom = () => {
    const price = parseFloat(customPrice)
    if (customSelected) {
      // Deselect custom
      setCustomSelected(false)
      setSelections(prev => {
        const next = prev.filter(s => s.level !== 'custom')
        recalcQuantities(next, distribution)
        return next
      })
    } else {
      if (isNaN(price) || !customPrice) return
      const validationError = validatePrice(price)
      if (validationError) {
        alert(validationError)
        return
      }
      if (selections.length >= MAX_TARGETS) return
      setCustomSelected(true)
      setSelections(prev => {
        const next = sortSelections([...prev, { price, level: 'custom', displayName: 'Custom' }])
        recalcQuantities(next, distribution)
        return next
      })
    }
  }

  /** Update custom price and re-sort if selected */
  const handleCustomPriceChange = (newPrice: string) => {
    setCustomPrice(newPrice)
    if (customSelected) {
      const price = parseFloat(newPrice)
      if (!isNaN(price) && price > 0) {
        setSelections(prev => {
          const next = sortSelections(
            prev.map(s => s.level === 'custom' ? { ...s, price } : s),
          )
          return next
        })
      }
    }
  }

  const orderedSelections = sortSelections(selections)

  // Check if a level is selected (by level name and price)
  const isLevelSelected = (level: string, price: number) =>
    selections.some(s => s.level === level && s.price === price)

  const handleSave = async () => {
    setSaving(true)
    try {
      // Stop mode — single select (unchanged)
      if (mode === 'stop') {
        const price = selectedValue
        if (price === null) return
        const validationError = validatePrice(price)
        if (validationError) {
          alert(validationError)
          return
        }
        // Resolve the level/zone name for the selected stop price
        const matchedLevel = relevantLevels.find(l => l.price === price)
        const matchedZone = !matchedLevel
          ? relevantZones.find(z => nearestZoneEdge(z, openPrice).price === price)
          : undefined
        let stopLevel: string | undefined
        let stopDisplayName: string | undefined
        if (matchedLevel) {
          stopLevel = matchedLevel.name
          stopDisplayName = matchedLevel.display_name || matchedLevel.name
        } else if (matchedZone) {
          const { edge } = nearestZoneEdge(matchedZone, openPrice)
          const dir = matchedZone.direction.charAt(0).toUpperCase()
            + matchedZone.direction.slice(1)
          stopLevel = `fvg_${matchedZone.direction}_${edge}`
          stopDisplayName = `${dir} Zone ${edge.charAt(0).toUpperCase() + edge.slice(1)}`
        }
        if (onSelect) {
          onSelect({ stopPrice: price, stopLevel, stopDisplayName })
          onClose()
          return
        }
        await api.updatePriceStopLoss(tradeId!, price, stopLevel)
        onUpdate?.()
        onClose()
        return
      }

      // Reprice mode — change one bracket's TP price; quantity is fixed and the
      // other slots are carried through untouched so editing one TP can't revert
      // another. Placeholder slots are dropped (the backend re-pads them) except
      // the one being edited, which becomes a real target.
      if (isReprice && repriceSlotIndex != null) {
        const price = selectedValue
        if (price === null) return
        const validationError = validatePrice(price)
        if (validationError) {
          alert(validationError)
          return
        }
        const matchedLevel = relevantLevels.find(l => l.price === price)
        const matchedZone = !matchedLevel
          ? relevantZones.find(z => nearestZoneEdge(z, openPrice).price === price)
          : undefined
        let level = 'custom'
        let displayName = 'Custom'
        if (matchedLevel) {
          level = matchedLevel.name
          displayName = matchedLevel.display_name || matchedLevel.name
        } else if (matchedZone) {
          const { edge } = nearestZoneEdge(matchedZone, openPrice)
          const dir = matchedZone.direction.charAt(0).toUpperCase()
            + matchedZone.direction.slice(1)
          level = `fvg_${matchedZone.direction}_${edge}`
          displayName = `${dir} Zone ${edge.charAt(0).toUpperCase() + edge.slice(1)}`
        }
        const entry = entryPrice ?? openPrice
        const points = direction === 'long' ? price - entry : entry - price
        const slots = (initialTargets ?? []).map(t => ({
          points: t.points,
          quantity: t.quantity,
          level: t.level ?? 'custom',
          price: t.price,
          displayName: t.displayName,
        }))
        slots[repriceSlotIndex] = {
          points,
          quantity: slots[repriceSlotIndex]?.quantity ?? posQty,
          level,
          price,
          displayName,
        }
        const realSlots = slots.filter((t, i) =>
          i === repriceSlotIndex || t.level !== 'placeholder'
        )
        await api.updateTargets(
          tradeId!,
          realSlots as { points: number; quantity: number; level: string }[],
        )
        onUpdate?.()
        onClose()
        return
      }

      // Target mode — multi-select (or remainder-only)
      if (orderedSelections.length === 0 && !hasRemainderTarget) return
      const entry = entryPrice ?? openPrice

      const targets: {
        points: number
        quantity: number
        level?: string
        price?: number
        displayName?: string
      }[] = orderedSelections.map((sel, idx) => ({
        points: direction === 'long' ? sel.price - entry : entry - sel.price,
        quantity: quantities[idx] ?? 0,
        level: sel.level,
        price: sel.price,
        displayName: sel.displayName,
      }))

      if (remainderEnabled && remainderQty > 0 && orderedSelections.length < MAX_TARGETS) {
        const remainderPrice = direction === 'long' ? entry + remainderPts : entry - remainderPts
        targets.push({
          points: remainderPts,
          quantity: remainderQty,
          level: 'remainder',
          price: remainderPrice,
          displayName: 'Remainder',
        })
      }

      if (onSelect) {
        onSelect({ targets })
        onClose()
        return
      }

      await api.updateTargets(
        tradeId!,
        targets as { points: number; quantity: number; level: string }[],
      )
      onUpdate?.()
      onClose()
    } catch (error) {
      console.error('Failed to update:', error)
    } finally {
      setSaving(false)
    }
  }

  // Cluster detection: levels within threshold are "same level"
  const CLUSTER_THRESHOLD = ticker.startsWith('MNQ') ? 7.5 : 3 // 3 pts MES, 7.5 pts MNQ
  const levelClustersWithNext = relevantLevels.map((level, idx) => {
    if (idx >= relevantLevels.length - 1) return false
    return Math.abs(level.price - relevantLevels[idx + 1].price) <= CLUSTER_THRESHOLD
  })
  const levelClusterGroup = assignClusterGroups(levelClustersWithNext)

  const zoneClustersWithNext = relevantZones.map((zone, idx) => {
    if (idx >= relevantZones.length - 1) return false
    const price = nearestZoneEdge(zone, openPrice).price
    const nextPrice = nearestZoneEdge(relevantZones[idx + 1], openPrice).price
    return Math.abs(price - nextPrice) <= CLUSTER_THRESHOLD
  })
  const lastLevelGroup = levelClusterGroup.length > 0 ? Math.max(...levelClusterGroup) : -1
  const zoneClusterGroup = assignClusterGroups(zoneClustersWithNext, lastLevelGroup)

  // Total qty used by level targets
  const totalLevelQty = quantities.reduce((a, b) => a + b, 0)
  const totalQtyWithRemainder = totalLevelQty + (remainderEnabled ? remainderQty : 0)
  const runners = posQty - totalQtyWithRemainder

  // Max qty a TP at `excludeIdx` can claim without over-allocating the position
  // (sum of other TPs + remainder must leave room).
  const tpQtyCap = (excludeIdx: number) =>
    Math.max(
      0,
      posQty
        - quantities.reduce((acc, q, i) => i === excludeIdx ? acc : acc + (q || 0), 0)
        - (remainderEnabled ? remainderQty : 0),
    )
  const remainderQtyCap = Math.max(0, posQty - totalLevelQty)

  const hasRemainderTarget = remainderEnabled && remainderQty > 0
  const canSave = singleSelect
    ? selectedValue !== null
    : orderedSelections.length > 0 || hasRemainderTarget

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent className='max-w-3xl min-w-[480px] max-h-[85vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <DialogTitle className='text-xl'>
            {isReprice
              ? `Edit TP ${repriceSlotIndex! + 1} Price for ${
                direction === 'long' ? 'Long' : 'Short'
              } ${ticker}`
              : mode === 'target'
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
                {relevantLevels.map((level, idx) => {
                  const selected = singleSelect
                    ? selectedSource === 'level' && selectedValue === level.price
                    : isLevelSelected(level.name, level.price)
                  const targetNum = !singleSelect
                    ? getTargetNumber(level.name, level.price)
                    : null
                  const distance = level.price - livePrice
                  const stale = level.timestamp ? isLevelStale(level) : false
                  const atMax = !singleSelect && selections.length >= MAX_TARGETS && !selected
                  const clustersWithPrev = idx > 0 && levelClustersWithNext[idx - 1]
                  const clustersWithNext = levelClustersWithNext[idx]
                  const inCluster = clustersWithPrev || clustersWithNext
                  return (
                    <div
                      key={`${level.name}:${level.price}`}
                      className='flex gap-0'
                      style={clustersWithPrev ? { marginTop: -4 } : undefined}
                    >
                      {/* Cluster bar */}
                      <div className='w-1 shrink-0' style={{ marginTop: -1, marginBottom: -1 }}>
                        {inCluster && (
                          <div
                            className='w-full h-full rounded-full'
                            style={{
                              backgroundColor:
                                CLUSTER_COLORS[levelClusterGroup[idx] % CLUSTER_COLORS.length],
                            }}
                          />
                        )}
                      </div>
                      <button
                        onClick={() => {
                          if (!singleSelect) {
                            toggleSelection(
                              level.price,
                              level.name,
                              level.display_name || level.name,
                            )
                          } else {
                            const validationError = validatePrice(level.price)
                            if (validationError) {
                              alert(validationError)
                              return
                            }
                            setSelectedValue(level.price)
                            setSelectedSource('level')
                          }
                        }}
                        disabled={atMax}
                        style={{ paddingLeft: 20, paddingRight: 20 }}
                        className={`flex-1 flex items-center justify-between py-3 rounded-lg border-2 transition-all ${
                          atMax
                            ? 'border-border opacity-40 cursor-not-allowed'
                            : selected
                            ? 'border-primary bg-primary/5'
                            : 'border-border hover:border-primary/50 hover:bg-muted/50'
                        }`}
                      >
                        <div className='flex items-center gap-3'>
                          {!singleSelect && targetNum && <TargetBadge number={targetNum} />}
                          {singleSelect && <SelectionDotSlot selected={selected} />}
                          <div className='text-left'>
                            <div className='font-medium'>{level.display_name || level.name}</div>
                            <div
                              style={{ marginTop: 8 }}
                              className={`text-xs flex items-center gap-1 ${
                                stale ? 'text-yellow-500' : 'text-blue-400'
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
                          <div
                            className={`text-xs ${
                              distance > 0 ? 'text-green-600' : 'text-red-600'
                            }`}
                            style={{ marginTop: 8 }}
                          >
                            {Math.abs(distance).toFixed(1)} pts {distance > 0 ? 'above' : 'below'}
                          </div>
                        </div>
                      </button>
                    </div>
                  )
                })}
              </div>
              {levelsCanScroll && (
                <div className='absolute bottom-0 left-0 right-0 h-16 bg-gradient-to-t from-card to-transparent pointer-events-none' />
              )}
            </div>
          </div>

          {/* Custom Price Card */}
          {mode === 'target' && !isReprice
            ? (
              <div>
                <h3 className='text-sm font-semibold mb-3'>Custom Target</h3>
                <button
                  onClick={() => {
                    if (customSelected) {
                      toggleCustom()
                    } else if (customPrice) {
                      toggleCustom()
                    }
                  }}
                  disabled={!customSelected && (selections.length >= MAX_TARGETS || !customPrice)}
                  className={`w-full flex items-center justify-between p-3 rounded-lg border-2 transition-all ${
                    customSelected
                      ? 'border-primary bg-primary/5'
                      : !customPrice || selections.length >= MAX_TARGETS
                      ? 'border-border opacity-40 cursor-not-allowed'
                      : 'border-border hover:border-primary/50 hover:bg-muted/50'
                  }`}
                >
                  <div className='flex items-center gap-3'>
                    {customSelected && (() => {
                      const num = getTargetNumber('custom', parseFloat(customPrice) || 0)
                      return num ? <TargetBadge number={num} /> : null
                    })()}
                    <div className='text-left'>
                      <div className='font-medium'>Custom Price</div>
                      <div className='text-xs text-muted-foreground'>
                        Enter a specific price target
                      </div>
                    </div>
                  </div>
                  <div className='flex items-center gap-2' onClick={e => e.stopPropagation()}>
                    <span className='text-sm text-muted-foreground'>$</span>
                    <input
                      type='number'
                      step='0.25'
                      value={customPrice}
                      onChange={(e) => handleCustomPriceChange(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && customPrice && !customSelected) {
                          toggleCustom()
                        }
                      }}
                      placeholder='Price'
                      className='w-28 px-2 py-1.5 border rounded bg-background text-sm text-right'
                    />
                  </div>
                </button>
              </div>
            )
            : (
              <div>
                <h3 className='text-sm font-semibold mb-3'>
                  {isReprice ? 'Custom TP Price' : 'Custom Stop'}
                </h3>
                <div className='flex gap-0'>
                  {/* Spacer to match cluster bar width on level cards */}
                  <div className='w-1 shrink-0' />
                  <button
                    onClick={() => {
                      const price = parseFloat(customPrice)
                      if (!isNaN(price) && price > 0) {
                        const err = validatePrice(price)
                        if (err) {
                          alert(err)
                          return
                        }
                        setSelectedValue(price)
                        setSelectedSource('custom')
                      }
                    }}
                    disabled={!customPrice || isNaN(parseFloat(customPrice))}
                    style={{ paddingLeft: 20, paddingRight: 20 }}
                    className={`flex-1 flex items-center justify-between py-3 rounded-lg border-2 transition-all ${
                      selectedSource === 'custom' && selectedValue != null
                        ? 'border-primary bg-primary/5'
                        : !customPrice
                        ? 'border-border opacity-40 cursor-not-allowed'
                        : 'border-border hover:border-primary/50 hover:bg-muted/50'
                    }`}
                  >
                    <div className='flex items-center gap-3'>
                      <SelectionDotSlot
                        selected={selectedSource === 'custom' && selectedValue != null}
                      />
                      <div className='text-left'>
                        <div className='font-medium'>Custom Price</div>
                        <div className='text-xs text-muted-foreground'>
                          {isReprice
                            ? 'Enter a specific price target'
                            : 'Enter a specific stop price'}
                        </div>
                      </div>
                    </div>
                    <div className='flex items-center gap-2' onClick={e => e.stopPropagation()}>
                      <span className='text-sm text-muted-foreground'>$</span>
                      <input
                        type='number'
                        step='0.25'
                        value={customPrice}
                        onChange={(e) => {
                          setCustomPrice(e.target.value)
                          const p = parseFloat(e.target.value)
                          if (!isNaN(p) && p > 0) {
                            setSelectedValue(p)
                            setSelectedSource('custom')
                          }
                        }}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            const price = parseFloat(customPrice)
                            if (!isNaN(price)) {
                              const err = validatePrice(price)
                              if (err) {
                                alert(err)
                                return
                              }
                              setSelectedValue(price)
                              setSelectedSource('custom')
                            }
                          }
                        }}
                        placeholder='Price'
                        className='w-28 px-2 py-1.5 border rounded bg-background text-sm text-right'
                      />
                    </div>
                  </button>
                </div>
              </div>
            )}

          {/* Zones Section */}
          <div>
            <h3 className='text-sm font-semibold mb-3'>
              Zones ({relevantZones.length}){' '}
              <span className='text-xs text-muted-foreground font-normal'>
                within {maxDistance}{' '}
                points{livePrice > 0 ? ` (~${(maxDistance / livePrice * 100).toFixed(1)}%)` : ''}
              </span>
            </h3>
            {relevantZones.length === 0 && (
              <div className='text-sm text-muted-foreground py-2'>No nearby zones</div>
            )}
            <div className='relative'>
              <div
                ref={zonesScrollRef}
                onScroll={checkZonesScroll}
                className='space-y-2 max-h-[470px] overflow-y-auto'
              >
                {relevantZones.map((zone, zIdx) => {
                  const { edge: zoneEdge, price: relevantPrice } = nearestZoneEdge(zone, openPrice)
                  const zoneLevelName = `fvg_${zone.direction}_${zoneEdge}`
                  const selected = singleSelect
                    ? selectedSource === 'level' && selectedValue === relevantPrice
                    : isLevelSelected(zoneLevelName, relevantPrice)
                  const targetNum = !singleSelect
                    ? getTargetNumber(zoneLevelName, relevantPrice)
                    : null
                  const distance = relevantPrice - livePrice
                  const atMax = !singleSelect && selections.length >= MAX_TARGETS && !selected
                  const dirTitle = zone.direction.charAt(0).toUpperCase() + zone.direction.slice(1)
                  const edgeTitle = zoneEdge.charAt(0).toUpperCase() + zoneEdge.slice(1)
                  const healthPct = zone.health != null ? Math.round(zone.health * 100) : null
                  const zoneDate = zone.timestamp ? new Date(zone.timestamp) : null
                  const zClustersWithPrev = zIdx > 0 && zoneClustersWithNext[zIdx - 1]
                  const zClustersWithNext = zoneClustersWithNext[zIdx]
                  const zInCluster = zClustersWithPrev || zClustersWithNext
                  return (
                    <div
                      key={`${zone.zone_type}:${zone.top}:${zone.bottom}`}
                      className='flex gap-0'
                      style={zClustersWithPrev ? { marginTop: -4 } : undefined}
                    >
                      {/* Cluster bar */}
                      <div className='w-1 shrink-0' style={{ marginTop: -1, marginBottom: -1 }}>
                        {zInCluster && (
                          <div
                            className='w-full h-full rounded-full'
                            style={{
                              backgroundColor:
                                CLUSTER_COLORS[zoneClusterGroup[zIdx] % CLUSTER_COLORS.length],
                            }}
                          />
                        )}
                      </div>
                      <button
                        onClick={() => {
                          if (!singleSelect) {
                            const displayName = `${dirTitle} Zone ${edgeTitle}`
                            toggleSelection(relevantPrice, zoneLevelName, displayName)
                          } else {
                            const validationError = validatePrice(relevantPrice)
                            if (validationError) {
                              alert(validationError)
                              return
                            }
                            setSelectedValue(relevantPrice)
                            setSelectedSource('level')
                          }
                        }}
                        disabled={atMax}
                        style={{ paddingLeft: 20, paddingRight: 20 }}
                        className={`flex-1 flex items-center justify-between py-3 rounded-lg border-2 transition-all ${
                          atMax
                            ? 'border-border opacity-40 cursor-not-allowed'
                            : selected
                            ? 'border-primary bg-primary/5'
                            : 'border-border hover:border-primary/50 hover:bg-muted/50'
                        }`}
                      >
                        <div className='flex items-center gap-3'>
                          {!singleSelect && targetNum && <TargetBadge number={targetNum} />}
                          {singleSelect && <SelectionDotSlot selected={selected} />}
                          <div className='text-left'>
                            <div className='font-medium capitalize flex items-center gap-2'>
                              {zone.direction} Zone
                              {healthPct != null && (
                                <span className='inline-flex items-center gap-1'>
                                  <span
                                    className='inline-block rounded-full h-1.5'
                                    style={{
                                      width: 40,
                                      background: `linear-gradient(to right, ${
                                        healthPct >= 70
                                          ? '#22c55e'
                                          : healthPct >= 40
                                          ? '#f59e0b'
                                          : '#ef4444'
                                      } ${healthPct}%, #3f3f46 ${healthPct}%)`,
                                    }}
                                  />
                                  <span className='text-[10px] text-muted-foreground font-normal'>
                                    {healthPct}%
                                  </span>
                                </span>
                              )}
                            </div>
                            <div style={{ marginTop: 8 }} className='text-xs'>
                              <span className='text-muted-foreground'>
                                ${zone.top.toFixed(2)} - ${zone.bottom.toFixed(2)}
                              </span>
                              {zoneDate && (
                                <span className='text-blue-400 ml-2'>
                                  {zoneDate.toLocaleDateString('en-US', {
                                    month: 'short',
                                    day: 'numeric',
                                  })} {zoneDate.toLocaleTimeString('en-US', {
                                    hour: '2-digit',
                                    minute: '2-digit',
                                    hour12: false,
                                  })}
                                </span>
                              )}
                            </div>
                          </div>
                        </div>
                        <div className='text-right'>
                          <div className='font-semibold text-lg'>${relevantPrice.toFixed(2)}</div>
                          <div
                            className={`text-xs ${
                              distance > 0 ? 'text-green-600' : 'text-red-600'
                            }`}
                            style={{ marginTop: 8 }}
                          >
                            {Math.abs(distance).toFixed(1)} pts {distance > 0 ? 'above' : 'below'}
                          </div>
                        </div>
                      </button>
                    </div>
                  )
                })}
              </div>
              {zonesCanScroll && (
                <div className='absolute bottom-0 left-0 right-0 h-16 bg-gradient-to-t from-card to-transparent pointer-events-none' />
              )}
            </div>
          </div>

          {/* Reprice: quantity is locked by the bracket — show it read-only. */}
          {isReprice && (
            <div className='text-sm text-muted-foreground'>
              This take-profit closes{' '}
              <span className='font-semibold text-foreground'>{repriceQty}</span>{' '}
              contract{repriceQty === 1 ? '' : 's'} — fixed by its bracket.
            </div>
          )}

          {/* Take Profit Configuration (target mode, multi-contract) */}
          {mode === 'target' && !isReprice && posQty > 1 && (
            <div className='border rounded-lg p-4 bg-card space-y-3'>
              <label className='text-sm font-semibold block'>Take Profit Configuration</label>
              {/* One line per selected target */}
              {orderedSelections.map((sel, idx) => (
                <div key={`${sel.level}:${sel.price}`} className='flex items-center gap-2 text-sm'>
                  <TargetBadge number={idx + 1} size={22} />
                  <span className='text-muted-foreground'>Sell</span>
                  <input
                    type='number'
                    min='0'
                    step='1'
                    max={tpQtyCap(idx)}
                    value={quantities[idx] ?? 0}
                    onChange={(e) => {
                      const raw = Math.max(0, parseInt(e.target.value) || 0)
                      const val = Math.min(tpQtyCap(idx), raw)
                      setQuantities(prev => {
                        const next = [...prev]
                        next[idx] = val
                        return next
                      })
                    }}
                    className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                  />
                  <span className='text-muted-foreground'>
                    at ${sel.price.toFixed(2)}
                  </span>
                  <span className='text-xs text-muted-foreground/60 truncate flex-1'>
                    ({sel.displayName})
                  </span>
                  <button
                    type='button'
                    onClick={() => {
                      if (sel.level === 'custom') {
                        setCustomSelected(false)
                      }
                      setSelections(prev =>
                        prev.filter((_, i) =>
                          i !== idx
                        )
                      )
                      setQuantities(prev => prev.filter((_, i) => i !== idx))
                    }}
                    aria-label={`Remove target ${idx + 1}`}
                    className='text-white hover:text-red-500 transition-colors p-1 shrink-0'
                  >
                    <X size={16} />
                  </button>
                </div>
              ))}
              {/* Remainder line — disabled when MAX_TARGETS levels are selected */}
              <div
                className={`flex items-center text-sm ${
                  orderedSelections.length >= MAX_TARGETS ? 'opacity-30' : ''
                }`}
                style={{ marginLeft: 5, gap: 9 }}
              >
                <input
                  type='checkbox'
                  checked={remainderEnabled && orderedSelections.length < MAX_TARGETS}
                  onChange={(e) => {
                    if (orderedSelections.length >= MAX_TARGETS) return
                    setRemainderEnabled(e.target.checked)
                    if (e.target.checked) {
                      setRemainderQty(Math.max(1, posQty - totalLevelQty))
                    }
                  }}
                  disabled={orderedSelections.length >= MAX_TARGETS}
                  className='h-4 w-4'
                />
                {remainderEnabled && orderedSelections.length < MAX_TARGETS
                  ? (
                    <>
                      <span className='text-muted-foreground'>Sell</span>
                      <input
                        type='number'
                        min='0'
                        step='1'
                        max={remainderQtyCap}
                        value={remainderQty}
                        onChange={(e) => {
                          const raw = Math.max(0, parseInt(e.target.value) || 0)
                          setRemainderQty(Math.min(remainderQtyCap, raw))
                        }}
                        className='w-14 px-2 py-1.5 border rounded bg-background text-sm'
                      />
                      <span className='text-muted-foreground'>more at +</span>
                      <input
                        type='number'
                        min='1'
                        step='1'
                        value={remainderPts}
                        onChange={(e) =>
                          setRemainderPts(
                            Math.max(1, Math.floor(parseFloat(e.target.value) || 40)),
                          )}
                        className='w-16 px-2 py-1.5 border rounded bg-background text-sm'
                      />
                      <span className='text-muted-foreground'>pts</span>
                    </>
                  )
                  : (
                    <span className='text-muted-foreground/50'>
                      Sell more at fixed points
                    </span>
                  )}
              </div>
              {runners > 0 && (
                <div className='text-xs text-muted-foreground ml-6'>
                  This may leave {runners} runner{runners !== 1 ? 's' : ''}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Actions */}
        <div className='flex gap-2 pt-4 border-t mt-4'>
          <div className='flex-1' />
          <Button variant='outline' onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button
            onClick={handleSave}
            disabled={saving || !canSave}
          >
            {saving
              ? 'Saving...'
              : isReprice
              ? 'Set TP Price'
              : `Set ${mode === 'target' ? 'Target' : 'Stop'}`}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
