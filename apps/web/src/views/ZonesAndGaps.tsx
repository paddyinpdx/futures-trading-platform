import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { api } from '@/api/client'
import type { Zone } from '@/api/types'
import { cn } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'

// Format date for view title
function formatDateForTitle(dateStr: string): string {
  const today = new Date()
  const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
  if (dateStr === todayStr) return 'Today'
  const date = new Date(dateStr + 'T12:00:00')
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

const ZONE_DAYS_OPTIONS = [7, 14, 30, 60, 90]
const GAP_DAYS_OPTIONS = [30, 60, 90, 180, 365]

const getStoredValue = (key: string, defaultValue: number): number => {
  const stored = localStorage.getItem(key)
  return stored ? parseInt(stored, 10) : defaultValue
}

export function ZonesAndGaps() {
  const { gaps, currentPrice, globalDate } = useSystemStore()

  const [zones, setZones] = useState<Zone[]>([])
  const [loading, setLoading] = useState(true)
  const [zoneDaysBack, setZoneDaysBack] = useState(() => getStoredValue('zones-days-back', 30))
  const [gapDaysBack, setGapDaysBack] = useState(() => getStoredValue('gaps-days-back', 90))
  const [supplyFilter, setSupplyFilter] = useState<'relevant' | 'all'>('relevant')
  const [demandFilter, setDemandFilter] = useState<'relevant' | 'all'>('relevant')

  // Persist settings to localStorage
  useEffect(() => {
    localStorage.setItem('zones-days-back', zoneDaysBack.toString())
  }, [zoneDaysBack])

  useEffect(() => {
    localStorage.setItem('gaps-days-back', gapDaysBack.toString())
  }, [gapDaysBack])

  useEffect(() => {
    const fetchData = async () => {
      setLoading(true)
      try {
        // Calculate date range based on days back from the global date
        const endDate = new Date(globalDate + 'T12:00:00')
        const startDate = new Date(endDate)
        startDate.setDate(startDate.getDate() - zoneDaysBack)

        const formatDate = (d: Date) => {
          const year = d.getFullYear()
          const month = String(d.getMonth() + 1).padStart(2, '0')
          const day = String(d.getDate()).padStart(2, '0')
          return `${year}-${month}-${day}`
        }

        const allZones: Zone[] = []
        const tickers = ['SPX', 'MES1', 'MNQ1']

        const startDateParam = formatDate(startDate)
        const endDateParam = globalDate

        for (const ticker of tickers) {
          const zonesData = await api.getZones(ticker, startDateParam, endDateParam)
          allZones.push(...zonesData.map(z => ({ ...z, ticker })))
        }

        setZones(allZones)
      } catch (error) {
        console.error('Failed to fetch zones:', error)
      } finally {
        setLoading(false)
      }
    }

    fetchData()
  }, [zoneDaysBack, globalDate])

  const getZoneStyle = (zone: Zone) => {
    const type = zone.zone_type.toLowerCase()
    // bull/bull_fvg = demand (support), bear/bear_fvg = supply (resistance)
    const isDemand = type === 'demand' || type.includes('bull') || type.includes('demand')
    const isSupply = type === 'supply' || type.includes('bear') || type.includes('supply')

    if (isSupply || isDemand) {
      return {
        badge: {
          icon: '📦',
          label: isDemand ? 'Demand Zone' : 'Supply Zone',
          color: isDemand ? 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30' : 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30'
        },
        borderColor: isDemand ? 'border-l-green-500' : 'border-l-red-500',
        bgColor: isDemand ? 'bg-green-500/5' : 'bg-red-500/5'
      }
    }

    return {
      badge: { icon: '📦', label: 'Zone', color: 'bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 border-yellow-500/30' },
      borderColor: 'border-l-yellow-500',
      bgColor: 'bg-yellow-500/5'
    }
  }

  const getTickerStyle = (ticker: string) => {
    switch (ticker) {
      case 'MES1':
        return 'bg-cyan-500/20 text-cyan-300 border-cyan-400/40'
      case 'MNQ1':
        return 'bg-violet-500/20 text-violet-300 border-violet-400/40'
      case 'SPX':
        return 'bg-amber-500/20 text-amber-300 border-amber-400/40'
      default:
        return 'bg-slate-500/20 text-slate-300 border-slate-500/30'
    }
  }

  const shouldShowMagnet = (zone: Zone): boolean => {
    const zoneType = zone.zone_type.toLowerCase()
    const zoneSize = zone.top - zone.bottom
    const isSupply = zoneType === 'supply' || zoneType.includes('bear') || zoneType.includes('supply')
    const isDemand = zoneType === 'demand' || zoneType.includes('bull') || zoneType.includes('demand')

    // Show magnet for any zone > 4 points
    if (zoneSize > 4) {
      return true
    }

    // Show magnet for zones near current price (within 20 points)
    if (!currentPrice || zone.ticker !== 'SPX') return false

    if (isSupply) {
      // For supply (resistance), check if bottom is within 20 points
      return Math.abs(zone.bottom - currentPrice) <= 20
    } else if (isDemand) {
      // For demand (support), check if top is within 20 points
      return Math.abs(zone.top - currentPrice) <= 20
    }

    return false
  }

  // Filter zones (API already handles date filtering)
  const filteredZones = zones.filter((zone) => {
    // Filter out zones smaller than 0.75 points
    const zoneSize = zone.top - zone.bottom
    if (zoneSize < 0.75) return false

    return true
  })

  // Filter gaps by age (client-side)
  const cutoffDate = new Date()
  cutoffDate.setDate(cutoffDate.getDate() - gapDaysBack)
  const filteredGaps = gaps.filter((gap) => {
    const gapDate = new Date(gap.created_at)
    return gapDate >= cutoffDate
  })

  // Helper to classify zone type (handles bull_fvg, bear_fvg, supply, demand, etc.)
  const isSupplyZone = (zone: Zone) => {
    const type = zone.zone_type.toLowerCase()
    return type === 'supply' || type.includes('bear') || type.includes('supply')
  }
  const isDemandZone = (zone: Zone) => {
    const type = zone.zone_type.toLowerCase()
    return type === 'demand' || type.includes('bull') || type.includes('demand')
  }

  // Filter supply zones with smart fallback
  const allSupplyZones = filteredZones
    .filter(isSupplyZone)
    .sort((a, b) => b.top - a.top) // Descending by price (highest first)

  const relevantSupplyZones = allSupplyZones.filter(zone => {
    if (!currentPrice) return true // Show all if no price available
    if (zone.ticker !== 'SPX') return true // Show all non-SPX zones
    return zone.bottom > currentPrice && (zone.bottom - currentPrice) <= 50
  })

  // Use relevant zones, but fall back to all if relevant is empty
  const supplyZones = supplyFilter === 'all'
    ? allSupplyZones
    : relevantSupplyZones.length > 0
      ? relevantSupplyZones
      : allSupplyZones

  // Filter demand zones with smart fallback
  const allDemandZones = filteredZones
    .filter(isDemandZone)
    .sort((a, b) => b.bottom - a.bottom) // Descending by price (highest first)

  const relevantDemandZones = allDemandZones.filter(zone => {
    if (!currentPrice) return true // Show all if no price available
    if (zone.ticker !== 'SPX') return true // Show all non-SPX zones
    return zone.top < currentPrice && (currentPrice - zone.top) <= 50
  })

  // Use relevant zones, but fall back to all if relevant is empty
  const demandZones = demandFilter === 'all'
    ? allDemandZones
    : relevantDemandZones.length > 0
      ? relevantDemandZones
      : allDemandZones

  // Active gaps (filtered by age)
  const activeGaps = filteredGaps

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">Zones & Gaps for {formatDateForTitle(globalDate)}</h2>

        {/* Lookback Controls */}
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium text-muted-foreground">Zones:</span>
            <select
              value={zoneDaysBack}
              onChange={(e) => setZoneDaysBack(parseInt(e.target.value, 10))}
              className="px-3 py-1.5 text-sm bg-card border border-border rounded cursor-pointer"
              style={{ colorScheme: 'dark' }}
            >
              {ZONE_DAYS_OPTIONS.map((days) => (
                <option key={days} value={days}>
                  {days} days
                </option>
              ))}
            </select>
          </div>
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium text-muted-foreground">Gaps:</span>
            <select
              value={gapDaysBack}
              onChange={(e) => setGapDaysBack(parseInt(e.target.value, 10))}
              className="px-3 py-1.5 text-sm bg-card border border-border rounded cursor-pointer"
              style={{ colorScheme: 'dark' }}
            >
              {GAP_DAYS_OPTIONS.map((days) => (
                <option key={days} value={days}>
                  {days} days
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {/* Active Gaps Section */}
        <Card>
          <CardContent className="pt-6">
            <h3 className="text-lg font-semibold mb-4 flex items-center gap-2">
              <span>⚡</span>
              <span>Active Gaps</span>
            </h3>
            {activeGaps.length === 0 ? (
              <div className="flex items-center justify-center h-24">
                <p className="text-muted-foreground">No unfilled gaps in the last {gapDaysBack} days</p>
              </div>
            ) : (
              <div className="space-y-2">
                {activeGaps.map((gap) => {
                  const isGapUp = gap.direction === 'up'
                  const borderColor = isGapUp ? 'border-l-green-500' : 'border-l-red-500'
                  const bgColor = isGapUp ? 'bg-green-500/5' : 'bg-red-500/5'
                  const badgeColor = isGapUp
                    ? 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30'
                    : 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30'

                  return (
                    <div
                      key={gap.created_at}
                      className={cn(
                        "flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all",
                        borderColor,
                        bgColor
                      )}
                    >
                      {/* DateTime */}
                      <span className="text-xs text-muted-foreground font-mono whitespace-nowrap">
                        {new Date(gap.created_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}{' '}
                        {new Date(gap.created_at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })}
                      </span>

                      {/* Ticker Badge */}
                      <span className={cn(
                        "px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap",
                        getTickerStyle(gap.ticker)
                      )}>
                        {gap.ticker}
                      </span>

                      {/* Type Badge */}
                      <span className={cn(
                        "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                        badgeColor
                      )}>
                        <span className="text-yellow-500">⚡</span> Gap {gap.direction.charAt(0).toUpperCase() + gap.direction.slice(1)}
                      </span>

                      {/* Distance */}
                      <span className="flex-1 min-w-0 font-medium">
                        {gap.distance.toFixed(1)} points
                      </span>

                      {/* Fill Price */}
                      <span className="px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white">
                        Fill @ ${gap.fill_price.toFixed(2)}
                      </span>
                    </div>
                  )
                })}
              </div>
            )}
          </CardContent>
        </Card>

      {/* Zones Section */}
      {loading && zones.length === 0 ? (
        <Card>
          <CardContent className="flex items-center justify-center h-32">
            <p className="text-muted-foreground">Loading zones...</p>
          </CardContent>
        </Card>
      ) : filteredZones.length === 0 && activeGaps.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center h-40 gap-2">
            <p className="text-lg text-muted-foreground text-center">
              No zones or gaps match your filters
            </p>
          </CardContent>
        </Card>
      ) : null}

      {/* Supply Zones Section */}
      <Card>
        <CardContent className="pt-6">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-lg font-semibold flex items-center gap-2">
              <span>📦</span>
              <span>Supply Zones</span>
              <span className="text-2xl text-red-500">↓</span>
            </h3>
            <div className="flex items-center gap-2">
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      onClick={() => setSupplyFilter('relevant')}
                      className={cn(
                        "px-3 py-1.5 rounded-md text-sm font-medium transition-colors",
                        supplyFilter === 'relevant'
                          ? "bg-primary text-primary-foreground"
                          : "bg-muted text-muted-foreground hover:bg-muted/80"
                      )}
                    >
                      Relevant
                    </button>
                  </TooltipTrigger>
                  <TooltipContent className="bg-blue-600 text-white border-blue-600">
                    Zones within 50 points of current SPX price.
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
              <button
                onClick={() => setSupplyFilter('all')}
                className={cn(
                  "px-3 py-1.5 rounded-md text-sm font-medium transition-colors",
                  supplyFilter === 'all'
                    ? "bg-primary text-primary-foreground"
                    : "bg-muted text-muted-foreground hover:bg-muted/80"
                )}
              >
                All
              </button>
            </div>
          </div>
          {supplyZones.length === 0 ? (
            <div className="flex items-center justify-center py-8 text-muted-foreground">
              <p>No unfilled supply zones in the last {zoneDaysBack} days</p>
            </div>
          ) : (
            <div className="space-y-2">
              {supplyZones.map((zone, idx) => {
                const style = getZoneStyle(zone)
                const date = new Date(zone.timestamp)
                const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
                const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
                const showMagnet = shouldShowMagnet(zone)

                return (
                  <div
                    key={`${zone.zone_type}-${zone.direction}-${idx}`}
                    className={cn(
                      "flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all",
                      style.borderColor,
                      style.bgColor
                    )}
                  >
                    {/* DateTime */}
                    <span className="text-xs text-muted-foreground font-mono whitespace-nowrap">
                      {dateStr} {timeStr}
                    </span>

                    {/* Ticker Badge */}
                    <span className={cn(
                      "px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap",
                      getTickerStyle(zone.ticker || 'SPX')
                    )}>
                      {zone.ticker || 'SPX'}
                    </span>

                    {/* Type Badge */}
                    <span className={cn(
                      "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                      style.badge.color
                    )}>
                      {style.badge.icon} {style.badge.label}
                    </span>

                    {/* Magnet Indicator */}
                    {showMagnet && (
                      <TooltipProvider>
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <span className="text-lg cursor-pointer">🧲</span>
                          </TooltipTrigger>
                          <TooltipContent className="bg-blue-600 text-white border-blue-600">
                            All zones can act as a price magnet, but this one is noteworthy because it is at least 4 points tall or within 20 points of current price.
                          </TooltipContent>
                        </Tooltip>
                      </TooltipProvider>
                    )}

                    {/* Spacer */}
                    <span className="flex-1 min-w-0"></span>

                    {/* Zone Size and Range */}
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-mono font-bold text-blue-500">
                        +{(zone.top - zone.bottom).toFixed(2)}
                      </span>
                      <span className="px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white">
                        ${zone.bottom.toFixed(2)} - ${zone.top.toFixed(2)}
                      </span>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Demand Zones Section */}
      <Card>
        <CardContent className="pt-6">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-lg font-semibold flex items-center gap-2">
              <span>📦</span>
              <span>Demand Zones</span>
              <span className="text-2xl text-green-500">↑</span>
            </h3>
            <div className="flex items-center gap-2">
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      onClick={() => setDemandFilter('relevant')}
                      className={cn(
                        "px-3 py-1.5 rounded-md text-sm font-medium transition-colors",
                        demandFilter === 'relevant'
                          ? "bg-primary text-primary-foreground"
                          : "bg-muted text-muted-foreground hover:bg-muted/80"
                      )}
                    >
                      Relevant
                    </button>
                  </TooltipTrigger>
                  <TooltipContent className="bg-blue-600 text-white border-blue-600">
                    Zones within 50 points of current SPX price.
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
              <button
                onClick={() => setDemandFilter('all')}
                className={cn(
                  "px-3 py-1.5 rounded-md text-sm font-medium transition-colors",
                  demandFilter === 'all'
                    ? "bg-primary text-primary-foreground"
                    : "bg-muted text-muted-foreground hover:bg-muted/80"
                )}
              >
                All
              </button>
            </div>
          </div>
          {demandZones.length === 0 ? (
            <div className="flex items-center justify-center py-8 text-muted-foreground">
              <p>No unfilled demand zones in the last {zoneDaysBack} days</p>
            </div>
          ) : (
            <div className="space-y-2">
              {demandZones.map((zone, idx) => {
                const style = getZoneStyle(zone)
                const date = new Date(zone.timestamp)
                const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
                const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
                const showMagnet = shouldShowMagnet(zone)

                return (
                  <div
                    key={`${zone.zone_type}-${zone.direction}-${idx}`}
                    className={cn(
                      "flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all",
                      style.borderColor,
                      style.bgColor
                    )}
                  >
                    {/* DateTime */}
                    <span className="text-xs text-muted-foreground font-mono whitespace-nowrap">
                      {dateStr} {timeStr}
                    </span>

                    {/* Ticker Badge */}
                    <span className={cn(
                      "px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap",
                      getTickerStyle(zone.ticker || 'SPX')
                    )}>
                      {zone.ticker || 'SPX'}
                    </span>

                    {/* Type Badge */}
                    <span className={cn(
                      "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                      style.badge.color
                    )}>
                      {style.badge.icon} {style.badge.label}
                    </span>

                    {/* Magnet Indicator */}
                    {showMagnet && (
                      <TooltipProvider>
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <span className="text-lg cursor-pointer">🧲</span>
                          </TooltipTrigger>
                          <TooltipContent className="bg-blue-600 text-white border-blue-600">
                            All zones can act as a price magnet, but this one is noteworthy because it is at least 4 points tall or within 20 points of current price.
                          </TooltipContent>
                        </Tooltip>
                      </TooltipProvider>
                    )}

                    {/* Spacer */}
                    <span className="flex-1 min-w-0"></span>

                    {/* Zone Size and Range */}
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-mono font-bold text-blue-500">
                        +{(zone.top - zone.bottom).toFixed(2)}
                      </span>
                      <span className="px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white">
                        ${zone.top.toFixed(2)} - ${zone.bottom.toFixed(2)}
                      </span>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
