import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { Select } from '@/components/ui/select'
import { api } from '@/api/client'
import type { Level } from '@/api/types'
import { cn } from '@/lib/utils'

export function Levels() {
  const [levels, setLevels] = useState<Level[]>([])
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState<string>('all')
  const [ticker, setTicker] = useState<string>('MES1')

  useEffect(() => {
    const fetchLevels = async () => {
      setLoading(true)
      try {
        const data = await api.getLevels(ticker)
        setLevels(data)
      } catch (error) {
        console.error('Failed to fetch levels:', error)
      } finally {
        setLoading(false)
      }
    }

    fetchLevels()
  }, [ticker])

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
        badge: { icon: '📊', label: 'Moving Avg', color: 'bg-purple-500/20 text-purple-700 dark:text-purple-400 border-purple-500/30' },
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

  if (loading) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center h-64">
          <p className="text-muted-foreground">Loading levels...</p>
        </CardContent>
      </Card>
    )
  }

  if (levels.length === 0) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center h-64">
          <p className="text-muted-foreground">No levels available</p>
        </CardContent>
      </Card>
    )
  }

  const filteredLevels = levels.filter((level) => {
    if (filter === 'all') return true
    if (filter === 'ma') return level.source === 'MA'
    if (filter === 'vwap') return level.source === 'RVW' || level.source === 'DVW'
    if (filter === 'kdl') return level.source === 'KDL'
    if (filter === 'mpl') return level.source === 'MPL'
    return true
  })

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">Current Levels</h2>
        <div className="flex gap-2">
          <Select
            value={ticker}
            onChange={(e) => setTicker(e.target.value)}
            className="w-32"
          >
            <option value="SPX">SPX</option>
            <option value="MES1">MES1</option>
            <option value="MNQ1">MNQ1</option>
          </Select>
          <Select
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            className="w-48"
          >
            <option value="all">All Levels</option>
            <option value="ma">Moving Averages</option>
            <option value="vwap">VWAP</option>
            <option value="kdl">Key Daily Levels</option>
            <option value="mpl">Market Profile</option>
          </Select>
        </div>
      </div>

      <div className="space-y-1.5">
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
              <span className="px-2 py-0.5 rounded-md bg-slate-500/20 text-slate-700 dark:text-slate-300 border border-slate-500/30 text-xs font-bold whitespace-nowrap">
                {ticker}
              </span>

              {/* Level Type Badge */}
              <span className={cn(
                "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                style.badge.color
              )}>
                {style.badge.icon} {style.badge.label}
              </span>

              {/* Level Name */}
              <span className="flex-1 min-w-0 font-medium">
                {level.display_name || level.name}
              </span>

              {/* Price - Right justified */}
              <span className="px-2.5 py-1 rounded-full bg-indigo-500/20 text-indigo-700 dark:text-indigo-400 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap">
                ${level.price.toFixed(2)}
              </span>
            </div>
          )
        })}
      </div>
    </div>
  )
}
