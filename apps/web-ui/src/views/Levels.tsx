import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { api } from '@/api/client'
import type { Level, Zone } from '@/api/types'
import { cn } from '@/lib/utils'

// Source acronym mapping
const SOURCE_NAMES: Record<string, string> = {
  'RVW': 'VWAP',
  'DVW': 'VWAP',
  'MA': 'Moving Avg',
  'KDL': 'Key Levels',
  'MPL': 'Market Profile',
}

// Source display order and icons
const SOURCE_ORDER = [
  { name: 'Key Levels', icon: '🔑' },
  { name: 'Market Profile', icon: '📋' },
  { name: 'VWAP', icon: '〰️' },
  { name: 'Moving Avg', icon: '📈' },
]

export function Levels() {
  const [levels, setLevels] = useState<Level[]>([])
  const [zones, setZones] = useState<Zone[]>([])
  const [loading, setLoading] = useState(true)
  const [searchText, setSearchText] = useState('')
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [dateRange, setDateRange] = useState<{ start: string; end: string } | null>(null)
  const [selectedSources, setSelectedSources] = useState<string[]>(['Key Levels', 'Market Profile', 'VWAP', 'Moving Avg'])
  const [selectedTickers, setSelectedTickers] = useState<string[]>(['MES1'])
  const [showZones, setShowZones] = useState<boolean>(true)

  useEffect(() => {
    const fetchData = async () => {
      setLoading(true)
      try {
        // Fetch data for all selected tickers (including ! variants)
        const allLevels: Level[] = []
        const allZones: Zone[] = []

        for (const ticker of selectedTickers) {
          // Fetch both with and without ! suffix
          const tickerVariants = [ticker, `${ticker}!`]

          for (const variant of tickerVariants) {
            const [levelsData, zonesData] = await Promise.all([
              api.getLevels(variant),
              api.getZones(variant)
            ])
            // Normalize ticker display (remove ! for display)
            allLevels.push(...levelsData.map(l => ({ ...l, ticker })))
            allZones.push(...zonesData.map(z => ({ ...z, ticker })))
          }
        }

        setLevels(allLevels)
        setZones(allZones)
      } catch (error) {
        console.error('Failed to fetch levels/zones:', error)
      } finally {
        setLoading(false)
      }
    }

    fetchData()
  }, [selectedTickers])

  const handleLoadDateRange = () => {
    if (startDate && endDate) {
      setDateRange({ start: startDate, end: endDate })
    }
  }

  const handleClearDateRange = () => {
    setStartDate('')
    setEndDate('')
    setDateRange(null)
  }

  const handleSourceToggle = (source: string) => {
    if (selectedSources.includes(source)) {
      setSelectedSources(selectedSources.filter((s) => s !== source))
    } else {
      setSelectedSources([...selectedSources, source])
    }
  }

  const handleTickerToggle = (ticker: string) => {
    if (selectedTickers.includes(ticker)) {
      // Don't allow unchecking all tickers
      if (selectedTickers.length > 1) {
        setSelectedTickers(selectedTickers.filter((t) => t !== ticker))
      }
    } else {
      setSelectedTickers([...selectedTickers, ticker])
    }
  }

  const getLevelStyle = (level: Level) => {
    const name = level.name.toLowerCase()
    const displayName = (level.display_name || level.name).toLowerCase()

    // VWAP levels
    if (name.includes('vwap') || level.source === 'RVW' || level.source === 'DVW') {
      return {
        badge: { icon: '〰️', label: 'VWAP', color: 'bg-cyan-500/20 text-cyan-700 dark:text-cyan-400 border-cyan-500/30' },
        borderColor: 'border-l-cyan-500',
        bgColor: 'bg-cyan-500/5'
      }
    }

    // 8 EMA (Green like TradingView)
    if ((name.includes('8ema') || displayName.includes('8 ema'))) {
      return {
        badge: { icon: '📈', label: '8 EMA', color: 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30' },
        borderColor: 'border-l-green-500',
        bgColor: 'bg-green-500/5'
      }
    }

    // 21 EMA (Blue like TradingView)
    if ((name.includes('21ema') || displayName.includes('21 ema'))) {
      return {
        badge: { icon: '📈', label: '21 EMA', color: 'bg-blue-500/20 text-blue-700 dark:text-blue-400 border-blue-500/30' },
        borderColor: 'border-l-blue-500',
        bgColor: 'bg-blue-500/5'
      }
    }

    // 50 EMA (Light blue like TradingView)
    if ((name.includes('50ema') || displayName.includes('50 ema'))) {
      return {
        badge: { icon: '📈', label: '50 EMA', color: 'bg-sky-400/20 text-sky-600 dark:text-sky-400 border-sky-400/30' },
        borderColor: 'border-l-sky-400',
        bgColor: 'bg-sky-400/5'
      }
    }

    // 200 EMA/SMA (Maroon like TradingView)
    if ((name.includes('200ema') || name.includes('200sma') || displayName.includes('200 ema') || displayName.includes('200 sma'))) {
      return {
        badge: { icon: '📈', label: '200 MA', color: 'bg-red-900/30 text-red-900 dark:text-red-300 border-red-900/40' },
        borderColor: 'border-l-red-900',
        bgColor: 'bg-red-900/5'
      }
    }

    // Other MAs
    if (level.source === 'MA') {
      return {
        badge: { icon: '📈', label: 'Moving Avg', color: 'bg-purple-500/20 text-purple-700 dark:text-purple-400 border-purple-500/30' },
        borderColor: 'border-l-purple-500',
        bgColor: 'bg-purple-500/5'
      }
    }

    // POC (Point of Control)
    if (name.includes('poc')) {
      return {
        badge: { icon: '🎯', label: 'POC', color: 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-400 border-emerald-500/30' },
        borderColor: 'border-l-emerald-500',
        bgColor: 'bg-emerald-500/5'
      }
    }

    // VAH/VAL (Value Area)
    if (name.includes('vah') || name.includes('val')) {
      return {
        badge: { icon: '📏', label: 'Value Area', color: 'bg-lime-500/20 text-lime-700 dark:text-lime-400 border-lime-500/30' },
        borderColor: 'border-l-lime-500',
        bgColor: 'bg-lime-500/5'
      }
    }

    // RTH High/Low
    if (name.includes('rth')) {
      return {
        badge: { icon: '🔺', label: 'RTH Level', color: 'bg-amber-500/20 text-amber-700 dark:text-amber-400 border-amber-500/30' },
        borderColor: 'border-l-amber-500',
        bgColor: 'bg-amber-500/5'
      }
    }

    // Settlement
    if (name.includes('sett')) {
      return {
        badge: { icon: '⚖️', label: 'Settlement', color: 'bg-orange-500/20 text-orange-700 dark:text-orange-400 border-orange-500/30' },
        borderColor: 'border-l-orange-500',
        bgColor: 'bg-orange-500/5'
      }
    }

    // Market Profile Levels
    if (level.source === 'MPL') {
      return {
        badge: { icon: '📋', label: 'Profile', color: 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30' },
        borderColor: 'border-l-green-500',
        bgColor: 'bg-green-500/5'
      }
    }

    // Key Daily Levels
    if (level.source === 'KDL') {
      return {
        badge: { icon: '🔑', label: 'Key Level', color: 'bg-rose-500/20 text-rose-700 dark:text-rose-400 border-rose-500/30' },
        borderColor: 'border-l-rose-500',
        bgColor: 'bg-rose-500/5'
      }
    }

    // Default
    return {
      badge: { icon: '📍', label: 'Level', color: 'bg-slate-500/20 text-slate-700 dark:text-slate-400 border-slate-500/30' },
      borderColor: 'border-l-slate-500',
      bgColor: 'bg-slate-500/5'
    }
  }

  const getZoneStyle = (zone: Zone) => {
    const type = zone.zone_type.toLowerCase()
    const isDemand = type === 'demand'

    // Supply/Demand zones
    if (type === 'supply' || type === 'demand') {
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

    // Default zone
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

  const hasDateRange = dateRange !== null

  // Helper to check if item is from today
  const isToday = (timestamp: string) => {
    const itemDate = new Date(timestamp)
    const today = new Date()
    return (
      itemDate.getDate() === today.getDate() &&
      itemDate.getMonth() === today.getMonth() &&
      itemDate.getFullYear() === today.getFullYear()
    )
  }

  // Filter levels
  const filteredLevels = levels.filter((level) => {
    // Filter by source
    const sourceName = SOURCE_NAMES[level.source] || level.source
    if (!selectedSources.includes(sourceName)) return false

    // Filter by date range
    if (dateRange) {
      const start = new Date(dateRange.start + 'T00:00:00Z')
      const end = new Date(dateRange.end + 'T23:59:59.999Z')
      const levelDate = new Date(level.timestamp)
      if (levelDate < start || levelDate > end) return false
    } else {
      // Default: only show today's levels
      if (!isToday(level.timestamp)) return false
    }

    // Filter by search text
    if (searchText) {
      const searchLower = searchText.toLowerCase()
      const matchesSearch =
        level.name?.toLowerCase().includes(searchLower) ||
        level.display_name?.toLowerCase().includes(searchLower) ||
        level.source?.toLowerCase().includes(searchLower)
      return matchesSearch
    }

    return true
  })

  // Filter zones
  const filteredZones = zones.filter((zone) => {
    if (!showZones) return false

    // Filter by date range
    if (dateRange) {
      const start = new Date(dateRange.start + 'T00:00:00Z')
      const end = new Date(dateRange.end + 'T23:59:59.999Z')
      const zoneDate = new Date(zone.timestamp)
      if (zoneDate < start || zoneDate > end) return false
    } else {
      // Default: only show today's zones
      if (!isToday(zone.timestamp)) return false
    }

    // Filter by search text
    if (searchText) {
      const searchLower = searchText.toLowerCase()
      const matchesSearch =
        zone.zone_type?.toLowerCase().includes(searchLower) ||
        zone.direction?.toLowerCase().includes(searchLower)
      return matchesSearch
    }

    return true
  })

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">{hasDateRange ? 'Historical Levels & Zones' : "Today's Levels & Zones"}</h2>

        {/* Historical Date Range */}
        <div className="flex items-center gap-3">
          <span className="text-sm font-medium text-muted-foreground">Historical:</span>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
            placeholder="From"
            className="px-3 py-1.5 text-sm bg-card border border-border rounded cursor-pointer w-40"
            style={{ colorScheme: 'dark' }}
          />
          <span className="text-sm text-muted-foreground">to</span>
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
            placeholder="To"
            className="px-3 py-1.5 text-sm bg-card border border-border rounded cursor-pointer w-40"
            style={{ colorScheme: 'dark' }}
          />
          <button
            onClick={handleLoadDateRange}
            disabled={!startDate || !endDate}
            className="px-3 py-1.5 text-sm bg-primary text-primary-foreground rounded hover:bg-primary/90 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            Load
          </button>
          {(startDate || endDate) && (
            <button
              onClick={handleClearDateRange}
              className="px-3 py-1.5 text-sm bg-card border border-border rounded hover:bg-muted transition-colors"
            >
              Clear
            </button>
          )}
        </div>
      </div>

      {/* Filter Row */}
      <div className="flex items-center gap-4 flex-wrap">
        {/* Text Filter */}
        <input
          type="text"
          placeholder="Filter by text..."
          value={searchText}
          onChange={(e) => setSearchText(e.target.value)}
          className="px-3 py-2 bg-card border border-border rounded-md text-sm w-64"
        />

        {/* Ticker Filter */}
        <div className="flex items-center gap-2 px-3 py-2 bg-muted/30 rounded-md">
          {['MES1', 'MNQ1', 'SPX'].map((ticker) => (
            <label
              key={ticker}
              className="flex items-center gap-2 cursor-pointer hover:text-primary transition-colors"
              onClick={() => handleTickerToggle(ticker)}
            >
              <input
                type="checkbox"
                checked={selectedTickers.includes(ticker)}
                onChange={() => {}}
                className="w-4 h-4 rounded border-border"
              />
              <span className="text-sm">{ticker}</span>
            </label>
          ))}
        </div>

        {/* Source Filter */}
        <div className="flex items-center gap-2 px-3 py-2 bg-muted/30 rounded-md">
          {SOURCE_ORDER.map((sourceItem) => (
            <label
              key={sourceItem.name}
              className="flex items-center gap-2 cursor-pointer hover:text-primary transition-colors pr-2.5"
              onClick={() => handleSourceToggle(sourceItem.name)}
            >
              <input
                type="checkbox"
                checked={selectedSources.includes(sourceItem.name)}
                onChange={() => {}}
                className="w-4 h-4 rounded border-border"
              />
              <span className="text-sm flex items-center gap-1">
                <span>{sourceItem.icon}</span>
                <span>{sourceItem.name}</span>
              </span>
            </label>
          ))}
        </div>

        {/* Zones Toggle */}
        <div className="flex items-center gap-2 px-3 py-2 bg-muted/30 rounded-md">
          <label
            className="flex items-center gap-2 cursor-pointer hover:text-primary transition-colors"
            onClick={() => setShowZones(!showZones)}
          >
            <input
              type="checkbox"
              checked={showZones}
              onChange={() => {}}
              className="w-4 h-4 rounded border-border"
            />
            <span className="flex items-center gap-1.5">
              <span className="text-sm">Zones</span>
              <span className="px-2 py-0.5 rounded-full bg-yellow-500/20 text-yellow-600 text-xs font-medium">📦</span>
            </span>
          </label>
        </div>
      </div>

      {loading && (levels.length === 0 && zones.length === 0) ? (
        <Card>
          <CardContent className="flex items-center justify-center h-32">
            <p className="text-muted-foreground">Loading levels and zones...</p>
          </CardContent>
        </Card>
      ) : filteredLevels.length === 0 && filteredZones.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center h-40 gap-2">
            <p className="text-lg text-muted-foreground text-center">
              No levels or zones match your filters
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-2">
          {/* Levels */}
          {filteredLevels.map((level) => {
            const style = getLevelStyle(level)
            const date = new Date(level.timestamp)
            const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
            const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })

            return (
              <div
                key={level.name}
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
                  getTickerStyle(level.ticker || 'SPX')
                )}>
                  {level.ticker || 'SPX'}
                </span>

                {/* Type Badge */}
                <span className={cn(
                  "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                  style.badge.color
                )}>
                  {style.badge.icon} {style.badge.label}
                </span>

                {/* Name */}
                <span className="flex-1 min-w-0 font-medium">
                  {level.display_name || level.name}
                </span>

                {/* Price */}
                <span className="px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white">
                  ${level.price.toFixed(2)}
                </span>
              </div>
            )
          })}

          {/* Zones */}
          {filteredZones.map((zone, idx) => {
            const style = getZoneStyle(zone)
            const date = new Date(zone.timestamp)
            const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
            const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })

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

                {/* Spacer */}
                <span className="flex-1"></span>

                {/* Zone Range */}
                <span className="px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white">
                  ${zone.bottom.toFixed(2)} - ${zone.top.toFixed(2)}
                </span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
