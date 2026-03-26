import { api } from '@/api/client'
import type { Level } from '@/api/types'
import { UploadModal } from '@/components/common/UploadModal'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Dialog, DialogContent } from '@/components/ui/dialog'
import { cn, formatDateForTitle } from '@/lib/utils'
import { useLevelsFiltersStore } from '@/stores/useLevelsFiltersStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { Loader2, Upload, X } from 'lucide-react'
import { useEffect, useState } from 'react'

// Static vs Dynamic source classification
const STATIC_SOURCES = ['KDL', 'VPL']
const DYNAMIC_SOURCES = ['MA', 'RVW', '2DVW']

// Fallback display names for VPL levels (when display_name is missing from DB)
const VPL_DISPLAY_NAMES: Record<string, string> = {
  poc: 'Point of Control',
  vah: 'Value Area High',
  val: 'Value Area Low',
}

// Check if viewing today's date
function isToday(dateStr: string): boolean {
  const today = new Date()
  const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${
    String(today.getDate()).padStart(2, '0')
  }`
  return dateStr === todayStr
}

// Tickers to always fetch for static levels
const STATIC_TICKERS = ['MES', 'MNQ']

export function Levels() {
  // Persisted filter state
  const {
    searchText,
    setSearchText,
  } = useLevelsFiltersStore()
  const { globalDate, setGlobalDate, isMarketOpen } = useSystemStore()

  // Non-persisted state
  const [levels, setLevels] = useState<Level[]>([])
  const [loading, setLoading] = useState(true)
  const [showUpload, setShowUpload] = useState(false)
  const [activeTab, setActiveTab] = useState<'static' | 'dynamic'>('static')

  useEffect(() => {
    const fetchData = async () => {
      setLoading(true)
      try {
        // Fetch data for MES and MNQ
        const allLevels: Level[] = []

        for (const ticker of STATIC_TICKERS) {
          const levelsData = await api.getLevels(ticker, globalDate)
          allLevels.push(...levelsData.map(l => ({ ...l, ticker })))
        }

        setLevels(allLevels)
      } catch (error) {
        console.error('Failed to fetch levels:', error)
      } finally {
        setLoading(false)
      }
    }

    fetchData()
  }, [globalDate])

  const getLevelStyle = (level: Level) => {
    const name = level.name.toLowerCase()
    const displayName = (level.display_name || level.name).toLowerCase()

    // Gap Fill - special handling
    if (name === 'gap_fill' || displayName === 'gap fill') {
      return {
        badge: {
          icon: '⚡',
          label: 'Gap Fill',
          color: 'bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 border-yellow-500/30',
        },
        borderColor: 'border-l-yellow-500',
        bgColor: 'bg-yellow-500/5',
      }
    }

    // VWAP levels
    if (name.includes('vwap') || level.source === 'RVW' || level.source === '2DVW') {
      return {
        badge: {
          icon: '〰️',
          label: 'VWAP',
          color: 'bg-cyan-500/20 text-cyan-700 dark:text-cyan-400 border-cyan-500/30',
        },
        borderColor: 'border-l-cyan-500',
        bgColor: 'bg-cyan-500/5',
      }
    }

    // 8 EMA (Green like TradingView)
    if ((name.includes('8ema') || displayName.includes('8 ema'))) {
      return {
        badge: {
          icon: '📈',
          label: '8 EMA',
          color: 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30',
        },
        borderColor: 'border-l-green-500',
        bgColor: 'bg-green-500/5',
      }
    }

    // 21 EMA (Blue like TradingView)
    if ((name.includes('21ema') || displayName.includes('21 ema'))) {
      return {
        badge: {
          icon: '📈',
          label: '21 EMA',
          color: 'bg-blue-500/20 text-blue-700 dark:text-blue-400 border-blue-500/30',
        },
        borderColor: 'border-l-blue-500',
        bgColor: 'bg-blue-500/5',
      }
    }

    // 50 EMA (Light blue like TradingView)
    if ((name.includes('50ema') || displayName.includes('50 ema'))) {
      return {
        badge: {
          icon: '📈',
          label: '50 EMA',
          color: 'bg-sky-400/20 text-sky-600 dark:text-sky-400 border-sky-400/30',
        },
        borderColor: 'border-l-sky-400',
        bgColor: 'bg-sky-400/5',
      }
    }

    // 200 EMA/SMA (Maroon like TradingView)
    if (
      (name.includes('200ema') || name.includes('200sma') || displayName.includes('200 ema')
        || displayName.includes('200 sma'))
    ) {
      return {
        badge: {
          icon: '📈',
          label: '200 MA',
          color: 'bg-red-900/30 text-red-900 dark:text-red-300 border-red-900/40',
        },
        borderColor: 'border-l-red-900',
        bgColor: 'bg-red-900/5',
      }
    }

    // Other MAs
    if (level.source === 'MA') {
      return {
        badge: {
          icon: '📈',
          label: 'Moving Avg',
          color: 'bg-purple-500/20 text-purple-700 dark:text-purple-400 border-purple-500/30',
        },
        borderColor: 'border-l-purple-500',
        bgColor: 'bg-purple-500/5',
      }
    }

    // Volume Profile Levels (POC, VAH, VAL)
    if (level.source === 'VPL') {
      return {
        badge: {
          icon: '📏',
          label: 'VPL',
          color: 'bg-lime-500/20 text-lime-700 dark:text-lime-400 border-lime-500/30',
        },
        borderColor: 'border-l-lime-500',
        bgColor: 'bg-lime-500/5',
      }
    }

    // RTH High/Low
    if (name.includes('rth')) {
      return {
        badge: {
          icon: '🔺',
          label: 'RTH Level',
          color: 'bg-amber-500/20 text-amber-700 dark:text-amber-400 border-amber-500/30',
        },
        borderColor: 'border-l-amber-500',
        bgColor: 'bg-amber-500/5',
      }
    }

    // Settlement
    if (name.includes('sett')) {
      return {
        badge: {
          icon: '⚖️',
          label: 'Settlement',
          color: 'bg-orange-500/20 text-orange-700 dark:text-orange-400 border-orange-500/30',
        },
        borderColor: 'border-l-orange-500',
        bgColor: 'bg-orange-500/5',
      }
    }

    // Legacy POC source fallback
    if (name.includes('poc') || name.includes('vah') || name.includes('val')) {
      return {
        badge: {
          icon: '📏',
          label: 'VPL',
          color: 'bg-lime-500/20 text-lime-700 dark:text-lime-400 border-lime-500/30',
        },
        borderColor: 'border-l-lime-500',
        bgColor: 'bg-lime-500/5',
      }
    }

    // Key Daily Levels
    if (level.source === 'KDL') {
      return {
        badge: {
          icon: '🔑',
          label: 'Key Level',
          color: 'bg-rose-500/20 text-rose-700 dark:text-rose-400 border-rose-500/30',
        },
        borderColor: 'border-l-rose-500',
        bgColor: 'bg-rose-500/5',
      }
    }

    // Default
    return {
      badge: {
        icon: '📍',
        label: 'Level',
        color: 'bg-slate-500/20 text-slate-700 dark:text-slate-400 border-slate-500/30',
      },
      borderColor: 'border-l-slate-500',
      bgColor: 'bg-slate-500/5',
    }
  }

  // Get text color for level name and price based on level type
  const getLevelTextColor = (level: Level) => {
    const name = level.name.toLowerCase()

    // Highs - green
    if (name.includes('high')) {
      return 'text-green-400'
    }
    // Lows - red
    if (name.includes('low')) {
      return 'text-red-400'
    }
    // Settlement - maroon
    if (name.includes('sett')) {
      return 'text-red-800 dark:text-red-300'
    }
    // Halfbacks - blue
    if (name.includes('halfback')) {
      return 'text-blue-400'
    }
    // Default
    return 'text-foreground'
  }

  // Calculate ON and RTH range stats from levels
  const getRangeStats = (levelsList: Level[]) => {
    const findPrice = (name: string) => levelsList.find(l => l.name === name)?.price

    const onHigh = findPrice('on_high')
    const onLow = findPrice('on_low')
    const rthHigh = findPrice('prior_rth_high')
    const rthLow = findPrice('prior_rth_low')

    let onRange = null
    let onPct = null
    if (onHigh && onLow) {
      onRange = onHigh - onLow
      onPct = (onRange / onLow) * 100
    }

    let rthRange = null
    let rthPct = null
    if (rthHigh && rthLow) {
      rthRange = rthHigh - rthLow
      rthPct = (rthRange / rthLow) * 100
    }

    return { onRange, onPct, rthRange, rthPct }
  }

  const getTickerStyle = (ticker: string) => {
    switch (ticker) {
      case 'MES':
        return 'bg-cyan-500/20 text-cyan-300 border-cyan-400/40'
      case 'MNQ':
        return 'bg-violet-500/20 text-violet-300 border-violet-400/40'
      case 'SPX':
        return 'bg-amber-500/20 text-amber-300 border-amber-400/40'
      default:
        return 'bg-slate-500/20 text-slate-300 border-slate-500/30'
    }
  }

  // Filter and split levels into static and dynamic
  const filteredLevels = levels.filter((level) => {
    // Filter out gap_fill - it should only show on Zones & Gaps page
    if (level.name === 'gap_fill') return false

    // Filter by search text
    if (searchText) {
      const searchLower = searchText.toLowerCase()
      const matchesSearch = level.name?.toLowerCase().includes(searchLower)
        || level.display_name?.toLowerCase().includes(searchLower)
        || level.source?.toLowerCase().includes(searchLower)
      return matchesSearch
    }

    return true
  })

  // Split static levels by ticker and sort by price descending
  const mes1StaticLevels = filteredLevels
    .filter(l => STATIC_SOURCES.includes(l.source) && l.ticker === 'MES')
    .sort((a, b) => b.price - a.price)
  const mnq1StaticLevels = filteredLevels
    .filter(l => STATIC_SOURCES.includes(l.source) && l.ticker === 'MNQ')
    .sort((a, b) => b.price - a.price)
  // Split dynamic levels by ticker and sort by price descending
  const mes1DynamicLevels = filteredLevels
    .filter(l => DYNAMIC_SOURCES.includes(l.source) && l.ticker === 'MES')
    .sort((a, b) => b.price - a.price)
  const mnq1DynamicLevels = filteredLevels
    .filter(l => DYNAMIC_SOURCES.includes(l.source) && l.ticker === 'MNQ')
    .sort((a, b) => b.price - a.price)
  const otherLevels = filteredLevels.filter(l =>
    !STATIC_SOURCES.includes(l.source) && !DYNAMIC_SOURCES.includes(l.source)
  )

  // Determine dynamic levels section title
  const viewingToday = isToday(globalDate)
  const marketCurrentlyOpen = isMarketOpen()
  const dynamicSectionTitle = viewingToday && marketCurrentlyOpen
    ? 'Current Dynamic Levels'
    : 'Final Dynamic Levels'

  // Get the latest timestamp from dynamic levels for "as of" display
  const latestMes1DynamicTimestamp = mes1DynamicLevels.length > 0
    ? new Date(Math.max(...mes1DynamicLevels.map(l => new Date(l.timestamp).getTime())))
    : null
  const latestMnq1DynamicTimestamp = mnq1DynamicLevels.length > 0
    ? new Date(Math.max(...mnq1DynamicLevels.map(l => new Date(l.timestamp).getTime())))
    : null

  const renderLevelRow = (level: Level, showTimestamp: boolean, prevPrice?: number) => {
    const style = getLevelStyle(level)
    const textColor = getLevelTextColor(level)
    const date = new Date(level.timestamp)
    const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })

    return (
      <div
        key={`${level.ticker || 'SPX'}-${level.name}-${level.timestamp}-${level.price}`}
        className={cn(
          'flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all',
          style.borderColor,
          style.bgColor,
        )}
      >
        {/* Type Badge */}
        <span
          className={cn(
            'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
            style.badge.color,
          )}
        >
          {style.badge.icon} {style.badge.label}
        </span>

        {/* Timestamp (shown for Other levels) */}
        {showTimestamp && (
          <span className='text-xs text-muted-foreground font-mono whitespace-nowrap'>
            {timeStr}
          </span>
        )}

        {/* Name */}
        <span className={cn('flex-1 min-w-0 font-medium', textColor)}>
          {level.display_name || VPL_DISPLAY_NAMES[level.name] || level.name}
        </span>

        {/* Date badge for KDL levels */}
        {level.source === 'KDL' && level.timestamp && (
          <span className='px-1.5 py-0.5 rounded text-[10px] font-mono text-muted-foreground/60 bg-muted/30'>
            {new Date(level.timestamp).toLocaleDateString('en-US', {
              month: '2-digit',
              day: '2-digit',
              timeZone: 'America/Los_Angeles',
            })}
          </span>
        )}

        {/* Delta from previous level */}
        {prevPrice !== undefined && (
          <span
            className={cn(
              'text-xs font-mono',
              level.price - prevPrice >= 0 ? 'text-green-400' : 'text-red-400',
            )}
          >
            {level.price - prevPrice >= 0 ? '+' : ''}
            {(level.price - prevPrice).toFixed(2)}
          </span>
        )}

        {/* Price */}
        <span
          className={cn(
            'px-2.5 py-1 rounded-full bg-black/20 border border-white/10 text-xs font-mono font-bold whitespace-nowrap',
            textColor,
          )}
        >
          ${level.price.toFixed(2)}
        </span>
      </div>
    )
  }

  return (
    <div className='space-y-4'>
      {/* Header */}
      <div className='flex items-center justify-between'>
        <h2 className='text-2xl font-bold'>Levels for {formatDateForTitle(globalDate)}</h2>
        <Button
          variant='outline'
          size='sm'
          onClick={() => setShowUpload(true)}
          title='Upload CSV'
        >
          <Upload className='w-4 h-4' />
        </Button>
      </div>

      {/* Filter Row with Tabs */}
      <div className='flex items-center gap-4 flex-wrap'>
        {/* Tabs */}
        <div className='flex rounded-md border border-border overflow-hidden'>
          <button
            onClick={() => setActiveTab('static')}
            className={cn(
              'px-4 py-2 text-sm font-medium transition-colors',
              activeTab === 'static'
                ? 'bg-primary text-primary-foreground'
                : 'bg-card hover:bg-muted',
            )}
          >
            Static Levels
          </button>
          <button
            onClick={() => setActiveTab('dynamic')}
            className={cn(
              'px-4 py-2 text-sm font-medium transition-colors',
              activeTab === 'dynamic'
                ? 'bg-primary text-primary-foreground'
                : 'bg-card hover:bg-muted',
            )}
          >
            Dynamic Levels
          </button>
        </div>

        {/* Text Filter */}
        <div className='relative w-64'>
          <input
            type='text'
            placeholder='Filter by text...'
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            className='px-3 py-2 pr-8 bg-card border border-border rounded-md text-sm w-full'
          />
          {searchText && (
            <button
              onClick={() => setSearchText('')}
              className='absolute right-2 top-1/2 -translate-y-1/2 p-1 hover:bg-muted rounded transition-colors'
              aria-label='Clear search'
            >
              <X className='w-4 h-4 text-muted-foreground hover:text-foreground' />
            </button>
          )}
        </div>
      </div>

      {/* Loading spinner modal */}
      <Dialog open={loading} onOpenChange={() => {}}>
        <DialogContent className='max-w-xs'>
          <div className='flex flex-col items-center gap-3 py-4'>
            <Loader2 className='w-8 h-8 animate-spin text-primary' />
            <p className='text-sm text-muted-foreground'>
              Loading data for {formatDateForTitle(globalDate)}
            </p>
          </div>
        </DialogContent>
      </Dialog>

      {!loading && levels.length === 0
        ? null
        : (activeTab === 'static'
            ? (mes1StaticLevels.length === 0 && mnq1StaticLevels.length === 0)
            : (mes1DynamicLevels.length === 0 && mnq1DynamicLevels.length === 0
              && otherLevels.length === 0))
        ? (
          <Card>
            <CardContent className='flex flex-col items-center justify-center h-40 gap-2'>
              <p className='text-lg text-muted-foreground text-center'>
                No levels match your filters
              </p>
            </CardContent>
          </Card>
        )
        : (
          <div className='space-y-6'>
            {activeTab === 'static' && (
              <div className='space-y-6'>
                {/* MES Static Levels Section */}
                {mes1StaticLevels.length > 0 && (() => {
                  const stats = getRangeStats(mes1StaticLevels)
                  return (
                    <div className='space-y-2'>
                      <h3 className='text-lg font-semibold text-muted-foreground flex items-center gap-2'>
                        <span
                          className={cn(
                            'px-2 py-0.5 rounded-md border text-xs font-bold',
                            getTickerStyle('MES'),
                          )}
                        >
                          MES
                        </span>
                        <span>Static Levels</span>
                        <span className='flex-1' />
                        <span className='font-normal'>
                          {stats.onRange !== null && (
                            <>
                              ON Range:{' '}
                              <span className='text-blue-400'>
                                {stats.onRange.toFixed(2)} pts ({stats.onPct?.toFixed(2)}%)
                              </span>
                            </>
                          )}
                          {stats.onRange !== null && stats.rthRange !== null && ' | '}
                          {stats.rthRange !== null && (
                            <>
                              Prev RTH Range:{' '}
                              <span className='text-blue-400'>
                                {stats.rthRange.toFixed(2)} pts ({stats.rthPct?.toFixed(2)}%)
                              </span>
                            </>
                          )}
                        </span>
                      </h3>
                      <div className='space-y-2'>
                        {mes1StaticLevels.map((level, index) =>
                          renderLevelRow(
                            level,
                            false,
                            index > 0 ? mes1StaticLevels[index - 1].price : undefined,
                          )
                        )}
                      </div>
                    </div>
                  )
                })()}

                {/* MNQ Static Levels Section */}
                {mnq1StaticLevels.length > 0 && (() => {
                  const stats = getRangeStats(mnq1StaticLevels)
                  return (
                    <div className='space-y-2'>
                      <h3 className='text-lg font-semibold text-muted-foreground flex items-center gap-2'>
                        <span
                          className={cn(
                            'px-2 py-0.5 rounded-md border text-xs font-bold',
                            getTickerStyle('MNQ'),
                          )}
                        >
                          MNQ
                        </span>
                        <span>Static Levels</span>
                        <span className='flex-1' />
                        <span className='font-normal'>
                          {stats.onRange !== null && (
                            <>
                              ON Range:{' '}
                              <span className='text-blue-400'>
                                {stats.onRange.toFixed(2)} pts ({stats.onPct?.toFixed(2)}%)
                              </span>
                            </>
                          )}
                          {stats.onRange !== null && stats.rthRange !== null && ' | '}
                          {stats.rthRange !== null && (
                            <>
                              Prev RTH Range:{' '}
                              <span className='text-blue-400'>
                                {stats.rthRange.toFixed(2)} pts ({stats.rthPct?.toFixed(2)}%)
                              </span>
                            </>
                          )}
                        </span>
                      </h3>
                      <div className='space-y-2'>
                        {mnq1StaticLevels.map((level, index) =>
                          renderLevelRow(
                            level,
                            false,
                            index > 0 ? mnq1StaticLevels[index - 1].price : undefined,
                          )
                        )}
                      </div>
                    </div>
                  )
                })()}
              </div>
            )}

            {activeTab === 'dynamic' && (
              <div className='space-y-6'>
                {/* MES Dynamic Levels Section */}
                {mes1DynamicLevels.length > 0 && (
                  <div className='space-y-2'>
                    <h3 className='text-lg font-semibold text-muted-foreground flex items-center gap-2'>
                      <span
                        className={cn(
                          'px-2 py-0.5 rounded-md border text-xs font-bold',
                          getTickerStyle('MES'),
                        )}
                      >
                        MES
                      </span>
                      <span>{dynamicSectionTitle}</span>
                      {latestMes1DynamicTimestamp && (
                        <span className='text-sm font-normal text-muted-foreground/70'>
                          (as of {latestMes1DynamicTimestamp.toLocaleTimeString('en-US', {
                            hour: 'numeric',
                            minute: '2-digit',
                          })})
                        </span>
                      )}
                    </h3>
                    <div className='space-y-2'>
                      {mes1DynamicLevels.map((level, index) =>
                        renderLevelRow(
                          level,
                          false,
                          index > 0 ? mes1DynamicLevels[index - 1].price : undefined,
                        )
                      )}
                    </div>
                  </div>
                )}

                {/* MNQ Dynamic Levels Section */}
                {mnq1DynamicLevels.length > 0 && (
                  <div className='space-y-2'>
                    <h3 className='text-lg font-semibold text-muted-foreground flex items-center gap-2'>
                      <span
                        className={cn(
                          'px-2 py-0.5 rounded-md border text-xs font-bold',
                          getTickerStyle('MNQ'),
                        )}
                      >
                        MNQ
                      </span>
                      <span>{dynamicSectionTitle}</span>
                      {latestMnq1DynamicTimestamp && (
                        <span className='text-sm font-normal text-muted-foreground/70'>
                          (as of {latestMnq1DynamicTimestamp.toLocaleTimeString('en-US', {
                            hour: 'numeric',
                            minute: '2-digit',
                          })})
                        </span>
                      )}
                    </h3>
                    <div className='space-y-2'>
                      {mnq1DynamicLevels.map((level, index) =>
                        renderLevelRow(
                          level,
                          false,
                          index > 0 ? mnq1DynamicLevels[index - 1].price : undefined,
                        )
                      )}
                    </div>
                  </div>
                )}

                {/* Other Levels Section (unknown sources) */}
                {otherLevels.length > 0 && (
                  <div className='space-y-2'>
                    <h3 className='text-lg font-semibold text-muted-foreground flex items-center gap-2'>
                      <span>📊</span> Other Levels
                    </h3>
                    <div className='space-y-2'>
                      {otherLevels.map((level) => renderLevelRow(level, true))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

      {/* Upload Modal */}
      <UploadModal
        open={showUpload}
        onOpenChange={setShowUpload}
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
    </div>
  )
}
