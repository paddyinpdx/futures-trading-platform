import { api } from '@/api/client'
import type { Zone } from '@/api/types'
import { UploadModal } from '@/components/common/UploadModal'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn, formatDateForTitle } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import { Upload } from 'lucide-react'
import { useEffect, useState } from 'react'

const ZONE_DAYS_OPTIONS = [7, 14, 30, 60, 90]

const getStoredValue = (key: string, defaultValue: number): number => {
  const stored = localStorage.getItem(key)
  return stored ? parseInt(stored, 10) : defaultValue
}

export function Zones() {
  const { currentPrice, globalDate, setGlobalDate } = useSystemStore()

  const [zones, setZones] = useState<Zone[]>([])
  const [loading, setLoading] = useState(true)
  const [zoneDaysBack, setZoneDaysBack] = useState(() => getStoredValue('zones-days-back', 30))
  const [resistanceFilter, setResistanceFilter] = useState<'relevant' | 'all'>('relevant')
  const [supplyFilter, setSupplyFilter] = useState<'relevant' | 'all'>('relevant')
  const [demandFilter, setDemandFilter] = useState<'relevant' | 'all'>('relevant')
  const [supportFilter, setSupportFilter] = useState<'relevant' | 'all'>('relevant')
  const [showUpload, setShowUpload] = useState(false)

  // Persist settings to localStorage
  useEffect(() => {
    localStorage.setItem('zones-days-back', zoneDaysBack.toString())
  }, [zoneDaysBack])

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

    if (type === 'resistance') {
      return {
        badge: {
          icon: '',
          label: 'Resistance',
          color: 'bg-orange-500/20 text-orange-700 dark:text-orange-400 border-orange-500/30',
        },
        borderColor: 'border-l-orange-500',
        bgColor: 'bg-orange-500/5',
      }
    }
    if (type === 'support') {
      return {
        badge: {
          icon: '',
          label: 'Support',
          color: 'bg-teal-500/20 text-teal-700 dark:text-teal-400 border-teal-500/30',
        },
        borderColor: 'border-l-teal-500',
        bgColor: 'bg-teal-500/5',
      }
    }

    // bull/bull_fvg = demand, bear/bear_fvg = supply
    const isDemand = type === 'demand' || type.includes('bull') || type.includes('demand')
    const isSupply = type === 'supply' || type.includes('bear') || type.includes('supply')

    if (isSupply || isDemand) {
      return {
        badge: {
          icon: '',
          label: isDemand ? 'Demand Zone' : 'Supply Zone',
          color: isDemand
            ? 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30'
            : 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30',
        },
        borderColor: isDemand ? 'border-l-green-500' : 'border-l-red-500',
        bgColor: isDemand ? 'bg-green-500/5' : 'bg-red-500/5',
      }
    }

    return {
      badge: {
        icon: '',
        label: 'Zone',
        color: 'bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 border-yellow-500/30',
      },
      borderColor: 'border-l-yellow-500',
      bgColor: 'bg-yellow-500/5',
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
    const isSupply = zoneType === 'supply' || zoneType.includes('bear')
      || zoneType.includes('supply')
    const isDemand = zoneType === 'demand' || zoneType.includes('bull')
      || zoneType.includes('demand')
    const isRes = zoneType === 'resistance'
    const isSup = zoneType === 'support'

    // Show magnet for any zone > 4 points
    if (zoneSize > 4) {
      return true
    }

    // Show magnet for zones near current price (within 20 points)
    if (!currentPrice || zone.ticker !== 'SPX') return false

    if (isSupply || isRes) {
      // Above price: check if bottom is within 20 points
      return Math.abs(zone.bottom - currentPrice) <= 20
    } else if (isDemand || isSup) {
      // Below price: check if top is within 20 points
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

  // Helper to classify zone type (handles bull_fvg, bear_fvg, supply, demand, etc.)
  const isSupplyZone = (zone: Zone) => {
    const type = zone.zone_type.toLowerCase()
    return type === 'supply' || type.includes('bear') || type.includes('supply')
  }
  const isDemandZone = (zone: Zone) => {
    const type = zone.zone_type.toLowerCase()
    return type === 'demand' || type.includes('bull') || type.includes('demand')
  }
  const isResistanceZone = (zone: Zone) => zone.zone_type.toLowerCase() === 'resistance'
  const isSupportZone = (zone: Zone) => zone.zone_type.toLowerCase() === 'support'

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

  // Filter resistance zones with smart fallback
  const allResistanceZones = filteredZones
    .filter(isResistanceZone)
    .sort((a, b) => b.top - a.top) // Descending by price (highest first)

  const relevantResistanceZones = allResistanceZones.filter(zone => {
    if (!currentPrice) return true
    if (zone.ticker !== 'SPX') return true
    return zone.bottom > currentPrice && (zone.bottom - currentPrice) <= 50
  })

  const resistanceZones = resistanceFilter === 'all'
    ? allResistanceZones
    : relevantResistanceZones.length > 0
    ? relevantResistanceZones
    : allResistanceZones

  // Filter support zones with smart fallback
  const allSupportZones = filteredZones
    .filter(isSupportZone)
    .sort((a, b) => b.bottom - a.bottom) // Descending by price (highest first)

  const relevantSupportZones = allSupportZones.filter(zone => {
    if (!currentPrice) return true
    if (zone.ticker !== 'SPX') return true
    return zone.top < currentPrice && (currentPrice - zone.top) <= 50
  })

  const supportZones = supportFilter === 'all'
    ? allSupportZones
    : relevantSupportZones.length > 0
    ? relevantSupportZones
    : allSupportZones

  return (
    <div className='space-y-4'>
      {/* Header */}
      <div className='flex items-center justify-between'>
        <h2 className='text-2xl font-bold'>Zones for {formatDateForTitle(globalDate)}</h2>

        {/* Controls */}
        <div className='flex items-center gap-4'>
          <Button
            variant='outline'
            size='sm'
            onClick={() => setShowUpload(true)}
            title='Upload CSV'
          >
            <Upload className='w-4 h-4' />
          </Button>
          <div className='flex items-center gap-2'>
            <span className='text-sm font-medium text-muted-foreground'>Lookback:</span>
            <select
              value={zoneDaysBack}
              onChange={(e) => setZoneDaysBack(parseInt(e.target.value, 10))}
              className='px-3 py-1.5 text-sm bg-card border border-border rounded cursor-pointer'
              style={{ colorScheme: 'dark' }}
            >
              {ZONE_DAYS_OPTIONS.map((days) => (
                <option key={days} value={days}>
                  {days} days
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {/* Zones Section */}
      {loading && zones.length === 0
        ? (
          <Card>
            <CardContent className='flex items-center justify-center h-32'>
              <p className='text-muted-foreground'>Loading zones...</p>
            </CardContent>
          </Card>
        )
        : filteredZones.length === 0
        ? (
          <Card>
            <CardContent className='flex flex-col items-center justify-center h-40 gap-2'>
              <p className='text-lg text-muted-foreground text-center'>
                No zones match your filters
              </p>
            </CardContent>
          </Card>
        )
        : null}

      {/* Resistance Zones Section */}
      <Card>
        <CardContent className='pt-6'>
          <div className='flex items-center justify-between mb-4'>
            <h3 className='text-lg font-semibold flex items-center gap-2'>
              <span>Resistance Zones</span>
              <span className='text-2xl text-orange-500'>&#8595;</span>
            </h3>
            <div className='flex items-center gap-2'>
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      onClick={() => setResistanceFilter('relevant')}
                      className={cn(
                        'px-3 py-1.5 rounded-md text-sm font-medium transition-colors',
                        resistanceFilter === 'relevant'
                          ? 'bg-primary text-primary-foreground'
                          : 'bg-muted text-muted-foreground hover:bg-muted/80',
                      )}
                    >
                      Relevant
                    </button>
                  </TooltipTrigger>
                  <TooltipContent className='bg-blue-600 text-white border-blue-600'>
                    Zones within 50 points of current SPX price.
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
              <button
                onClick={() => setResistanceFilter('all')}
                className={cn(
                  'px-3 py-1.5 rounded-md text-sm font-medium transition-colors',
                  resistanceFilter === 'all'
                    ? 'bg-primary text-primary-foreground'
                    : 'bg-muted text-muted-foreground hover:bg-muted/80',
                )}
              >
                All
              </button>
            </div>
          </div>
          {resistanceZones.length === 0
            ? (
              <div className='flex items-center justify-center py-8 text-muted-foreground'>
                <p>No resistance zones in the last {zoneDaysBack} days</p>
              </div>
            )
            : (
              <div className='space-y-2'>
                {resistanceZones.map((zone, idx) => {
                  const style = getZoneStyle(zone)
                  const date = new Date(zone.timestamp)
                  const dateStr = date.toLocaleDateString('en-US', {
                    month: 'short',
                    day: 'numeric',
                  })
                  const timeStr = date.toLocaleTimeString('en-US', {
                    hour: 'numeric',
                    minute: '2-digit',
                  })
                  const showMagnet = shouldShowMagnet(zone)

                  return (
                    <div
                      key={`resistance-${idx}`}
                      className={cn(
                        'flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all',
                        style.borderColor,
                        style.bgColor,
                      )}
                    >
                      <span className='text-xs text-muted-foreground font-mono whitespace-nowrap'>
                        {dateStr} {timeStr}
                      </span>
                      <span
                        className={cn(
                          'px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap',
                          getTickerStyle(zone.ticker || 'SPX'),
                        )}
                      >
                        {zone.ticker || 'SPX'}
                      </span>
                      <span
                        className={cn(
                          'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
                          style.badge.color,
                        )}
                      >
                        {style.badge.icon} {style.badge.label}
                      </span>
                      {showMagnet && (
                        <TooltipProvider>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className='text-lg cursor-pointer'>&#129522;</span>
                            </TooltipTrigger>
                            <TooltipContent className='bg-blue-600 text-white border-blue-600'>
                              All zones can act as a price magnet, but this one is noteworthy
                              because it is at least 4 points tall or within 20 points of current
                              price.
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      )}
                      <span className='flex-1 min-w-0'></span>
                      <div className='flex items-center gap-2'>
                        <span className='text-xs font-mono font-bold text-blue-500'>
                          +{(zone.top - zone.bottom).toFixed(2)}
                        </span>
                        <span className='px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white'>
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

      {/* Supply Zones Section */}
      <Card>
        <CardContent className='pt-6'>
          <div className='flex items-center justify-between mb-4'>
            <h3 className='text-lg font-semibold flex items-center gap-2'>
              <span>Supply Zones</span>
              <span className='text-2xl text-red-500'>&#8595;</span>
            </h3>
            <div className='flex items-center gap-2'>
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      onClick={() => setSupplyFilter('relevant')}
                      className={cn(
                        'px-3 py-1.5 rounded-md text-sm font-medium transition-colors',
                        supplyFilter === 'relevant'
                          ? 'bg-primary text-primary-foreground'
                          : 'bg-muted text-muted-foreground hover:bg-muted/80',
                      )}
                    >
                      Relevant
                    </button>
                  </TooltipTrigger>
                  <TooltipContent className='bg-blue-600 text-white border-blue-600'>
                    Zones within 50 points of current SPX price.
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
              <button
                onClick={() => setSupplyFilter('all')}
                className={cn(
                  'px-3 py-1.5 rounded-md text-sm font-medium transition-colors',
                  supplyFilter === 'all'
                    ? 'bg-primary text-primary-foreground'
                    : 'bg-muted text-muted-foreground hover:bg-muted/80',
                )}
              >
                All
              </button>
            </div>
          </div>
          {supplyZones.length === 0
            ? (
              <div className='flex items-center justify-center py-8 text-muted-foreground'>
                <p>No unfilled supply zones in the last {zoneDaysBack} days</p>
              </div>
            )
            : (
              <div className='space-y-2'>
                {supplyZones.map((zone, idx) => {
                  const style = getZoneStyle(zone)
                  const date = new Date(zone.timestamp)
                  const dateStr = date.toLocaleDateString('en-US', {
                    month: 'short',
                    day: 'numeric',
                  })
                  const timeStr = date.toLocaleTimeString('en-US', {
                    hour: 'numeric',
                    minute: '2-digit',
                  })
                  const showMagnet = shouldShowMagnet(zone)

                  return (
                    <div
                      key={`${zone.zone_type}-${zone.direction}-${idx}`}
                      className={cn(
                        'flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all',
                        style.borderColor,
                        style.bgColor,
                      )}
                    >
                      {/* DateTime */}
                      <span className='text-xs text-muted-foreground font-mono whitespace-nowrap'>
                        {dateStr} {timeStr}
                      </span>

                      {/* Ticker Badge */}
                      <span
                        className={cn(
                          'px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap',
                          getTickerStyle(zone.ticker || 'SPX'),
                        )}
                      >
                        {zone.ticker || 'SPX'}
                      </span>

                      {/* Type Badge */}
                      <span
                        className={cn(
                          'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
                          style.badge.color,
                        )}
                      >
                        {style.badge.icon} {style.badge.label}
                      </span>

                      {/* Magnet Indicator */}
                      {showMagnet && (
                        <TooltipProvider>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className='text-lg cursor-pointer'>&#129522;</span>
                            </TooltipTrigger>
                            <TooltipContent className='bg-blue-600 text-white border-blue-600'>
                              All zones can act as a price magnet, but this one is noteworthy
                              because it is at least 4 points tall or within 20 points of current
                              price.
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      )}

                      {/* Spacer */}
                      <span className='flex-1 min-w-0'></span>

                      {/* Zone Size and Range */}
                      <div className='flex items-center gap-2'>
                        <span className='text-xs font-mono font-bold text-blue-500'>
                          +{(zone.top - zone.bottom).toFixed(2)}
                        </span>
                        <span className='px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white'>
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
        <CardContent className='pt-6'>
          <div className='flex items-center justify-between mb-4'>
            <h3 className='text-lg font-semibold flex items-center gap-2'>
              <span>Demand Zones</span>
              <span className='text-2xl text-green-500'>&#8593;</span>
            </h3>
            <div className='flex items-center gap-2'>
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      onClick={() => setDemandFilter('relevant')}
                      className={cn(
                        'px-3 py-1.5 rounded-md text-sm font-medium transition-colors',
                        demandFilter === 'relevant'
                          ? 'bg-primary text-primary-foreground'
                          : 'bg-muted text-muted-foreground hover:bg-muted/80',
                      )}
                    >
                      Relevant
                    </button>
                  </TooltipTrigger>
                  <TooltipContent className='bg-blue-600 text-white border-blue-600'>
                    Zones within 50 points of current SPX price.
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
              <button
                onClick={() => setDemandFilter('all')}
                className={cn(
                  'px-3 py-1.5 rounded-md text-sm font-medium transition-colors',
                  demandFilter === 'all'
                    ? 'bg-primary text-primary-foreground'
                    : 'bg-muted text-muted-foreground hover:bg-muted/80',
                )}
              >
                All
              </button>
            </div>
          </div>
          {demandZones.length === 0
            ? (
              <div className='flex items-center justify-center py-8 text-muted-foreground'>
                <p>No unfilled demand zones in the last {zoneDaysBack} days</p>
              </div>
            )
            : (
              <div className='space-y-2'>
                {demandZones.map((zone, idx) => {
                  const style = getZoneStyle(zone)
                  const date = new Date(zone.timestamp)
                  const dateStr = date.toLocaleDateString('en-US', {
                    month: 'short',
                    day: 'numeric',
                  })
                  const timeStr = date.toLocaleTimeString('en-US', {
                    hour: 'numeric',
                    minute: '2-digit',
                  })
                  const showMagnet = shouldShowMagnet(zone)

                  return (
                    <div
                      key={`${zone.zone_type}-${zone.direction}-${idx}`}
                      className={cn(
                        'flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all',
                        style.borderColor,
                        style.bgColor,
                      )}
                    >
                      {/* DateTime */}
                      <span className='text-xs text-muted-foreground font-mono whitespace-nowrap'>
                        {dateStr} {timeStr}
                      </span>

                      {/* Ticker Badge */}
                      <span
                        className={cn(
                          'px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap',
                          getTickerStyle(zone.ticker || 'SPX'),
                        )}
                      >
                        {zone.ticker || 'SPX'}
                      </span>

                      {/* Type Badge */}
                      <span
                        className={cn(
                          'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
                          style.badge.color,
                        )}
                      >
                        {style.badge.icon} {style.badge.label}
                      </span>

                      {/* Magnet Indicator */}
                      {showMagnet && (
                        <TooltipProvider>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className='text-lg cursor-pointer'>&#129522;</span>
                            </TooltipTrigger>
                            <TooltipContent className='bg-blue-600 text-white border-blue-600'>
                              All zones can act as a price magnet, but this one is noteworthy
                              because it is at least 4 points tall or within 20 points of current
                              price.
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      )}

                      {/* Spacer */}
                      <span className='flex-1 min-w-0'></span>

                      {/* Zone Size and Range */}
                      <div className='flex items-center gap-2'>
                        <span className='text-xs font-mono font-bold text-blue-500'>
                          +{zone.top && zone.bottom ? (zone.top - zone.bottom).toFixed(2) : '?'}
                        </span>
                        <span className='px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white'>
                          ${zone.top?.toFixed(2) ?? '?'} - ${zone.bottom?.toFixed(2) ?? '?'}
                        </span>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
        </CardContent>
      </Card>

      {/* Support Zones Section */}
      <Card>
        <CardContent className='pt-6'>
          <div className='flex items-center justify-between mb-4'>
            <h3 className='text-lg font-semibold flex items-center gap-2'>
              <span>Support Zones</span>
              <span className='text-2xl text-teal-500'>&#8593;</span>
            </h3>
            <div className='flex items-center gap-2'>
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      onClick={() => setSupportFilter('relevant')}
                      className={cn(
                        'px-3 py-1.5 rounded-md text-sm font-medium transition-colors',
                        supportFilter === 'relevant'
                          ? 'bg-primary text-primary-foreground'
                          : 'bg-muted text-muted-foreground hover:bg-muted/80',
                      )}
                    >
                      Relevant
                    </button>
                  </TooltipTrigger>
                  <TooltipContent className='bg-blue-600 text-white border-blue-600'>
                    Zones within 50 points of current SPX price.
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
              <button
                onClick={() => setSupportFilter('all')}
                className={cn(
                  'px-3 py-1.5 rounded-md text-sm font-medium transition-colors',
                  supportFilter === 'all'
                    ? 'bg-primary text-primary-foreground'
                    : 'bg-muted text-muted-foreground hover:bg-muted/80',
                )}
              >
                All
              </button>
            </div>
          </div>
          {supportZones.length === 0
            ? (
              <div className='flex items-center justify-center py-8 text-muted-foreground'>
                <p>No support zones in the last {zoneDaysBack} days</p>
              </div>
            )
            : (
              <div className='space-y-2'>
                {supportZones.map((zone, idx) => {
                  const style = getZoneStyle(zone)
                  const date = new Date(zone.timestamp)
                  const dateStr = date.toLocaleDateString('en-US', {
                    month: 'short',
                    day: 'numeric',
                  })
                  const timeStr = date.toLocaleTimeString('en-US', {
                    hour: 'numeric',
                    minute: '2-digit',
                  })
                  const showMagnet = shouldShowMagnet(zone)

                  return (
                    <div
                      key={`support-${idx}`}
                      className={cn(
                        'flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all',
                        style.borderColor,
                        style.bgColor,
                      )}
                    >
                      <span className='text-xs text-muted-foreground font-mono whitespace-nowrap'>
                        {dateStr} {timeStr}
                      </span>
                      <span
                        className={cn(
                          'px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap',
                          getTickerStyle(zone.ticker || 'SPX'),
                        )}
                      >
                        {zone.ticker || 'SPX'}
                      </span>
                      <span
                        className={cn(
                          'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
                          style.badge.color,
                        )}
                      >
                        {style.badge.icon} {style.badge.label}
                      </span>
                      {showMagnet && (
                        <TooltipProvider>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className='text-lg cursor-pointer'>&#129522;</span>
                            </TooltipTrigger>
                            <TooltipContent className='bg-blue-600 text-white border-blue-600'>
                              All zones can act as a price magnet, but this one is noteworthy
                              because it is at least 4 points tall or within 20 points of current
                              price.
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      )}
                      <span className='flex-1 min-w-0'></span>
                      <div className='flex items-center gap-2'>
                        <span className='text-xs font-mono font-bold text-blue-500'>
                          +{(zone.top - zone.bottom).toFixed(2)}
                        </span>
                        <span className='px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white'>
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

      {/* Upload Modal */}
      <UploadModal
        open={showUpload}
        onOpenChange={setShowUpload}
        dataType='zones'
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
    </div>
  )
}
