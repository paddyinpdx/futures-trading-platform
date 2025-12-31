import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { api } from '@/api/client'
import type { Condition } from '@/api/types'
import { cn } from '@/lib/utils'
import { X, Info, Star } from 'lucide-react'
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip as ChartTooltip, Legend, ResponsiveContainer } from 'recharts'

interface ConditionsCriteria {
  volatility: { min_percentile: number; excellent_threshold: number }
  overextension: { high_threshold: number; extreme_threshold: number }
  opinion_score: { prime_threshold: number; developing_threshold: number; weak_threshold: number }
  price_deviation: { significant_threshold: number }
}

export function Conditions() {
  const [conditions, setConditions] = useState<Condition[]>([])
  const [loading, setLoading] = useState(true)
  const [criteria, setCriteria] = useState<ConditionsCriteria | null>(null)
  const [selectedTickers, setSelectedTickers] = useState<string[]>(['SPX'])
  const [searchText, setSearchText] = useState('')
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [dateRange, setDateRange] = useState<{ start: string; end: string } | null>(null)
  const [activeView, setActiveView] = useState<'chart' | 'data'>('chart')
  const [visibleLines, setVisibleLines] = useState({
    opinion: true,
    overextension: true,
    volatility: true,
    deviation: true,
    timeMultiplier: true
  })

  // Fetch criteria once on mount
  useEffect(() => {
    const fetchCriteria = async () => {
      try {
        const criteriaData = await api.getConditionsCriteria()
        setCriteria(criteriaData)
      } catch (error) {
        console.error('Failed to fetch criteria:', error)
      }
    }
    fetchCriteria()
  }, [])

  useEffect(() => {
    const fetchData = async () => {
      setLoading(true)
      try {
        const allConditions: Condition[] = []
        const tickers = ['SPX', 'MES1', 'MNQ1']

        for (const ticker of tickers) {
          if (selectedTickers.includes(ticker)) {
            // Fetch more data when looking at historical range
            const limit = dateRange ? 1000 : 100
            const conditionsData = await api.getConditions(ticker, limit)
            allConditions.push(...conditionsData.map(c => ({ ...c, ticker })))
          }
        }

        setConditions(allConditions)
      } catch (error) {
        console.error('Failed to fetch conditions:', error)
      } finally {
        setLoading(false)
      }
    }

    fetchData()
  }, [selectedTickers, dateRange])

  const toggleTicker = (ticker: string) => {
    setSelectedTickers(prev =>
      prev.includes(ticker)
        ? prev.filter(t => t !== ticker)
        : [...prev, ticker]
    )
  }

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

  const getMomentumColor = (state: string | null) => {
    if (!state) return 'bg-slate-500/20 text-slate-300 border-slate-500/30'
    switch (state) {
      case 'BullAccel':
        return 'bg-green-500/20 text-green-300 border-green-500/30'
      case 'BullDecel':
        return 'bg-green-500/10 text-green-400 border-green-500/20'
      case 'BearAccel':
        return 'bg-red-500/20 text-red-300 border-red-500/30'
      case 'BearDecel':
        return 'bg-red-500/10 text-red-400 border-red-500/20'
      default:
        return 'bg-slate-500/20 text-slate-300 border-slate-500/30'
    }
  }

  const getOpinionColor = (score: number) => {
    if (score >= 7) return 'bg-green-500/20 text-green-300 border-green-500/30'
    if (score >= 4) return 'bg-yellow-500/20 text-yellow-300 border-yellow-500/30'
    return 'bg-red-500/20 text-red-300 border-red-500/30'
  }

  // Check if conditions are "good for trading" based on criteria from signal_qualifier
  const isVolatilityGoodForTrading = (volatility: number | null): boolean => {
    if (!criteria || volatility === null) return false
    return volatility >= criteria.volatility.excellent_threshold
  }

  const isOverextensionGoodForTrading = (overextension: number | null): boolean => {
    if (!criteria || overextension === null) return false
    return overextension >= criteria.overextension.high_threshold
  }

  const isPriceDeviationGoodForTrading = (deviation: number | null): boolean => {
    if (!criteria || deviation === null) return false
    return deviation >= criteria.price_deviation.significant_threshold
  }

  const getSessionLabel = (progress: number | null): string => {
    if (progress === null) return 'Pre/Post Market'
    if (progress < 15) return 'Early Session'
    if (progress < 70) return 'Mid-Day Session'
    return 'Late Session'
  }

  const getSessionTooltip = (progress: number | null): string => {
    if (progress === null) return 'Outside regular trading hours (9:30 AM - 4:00 PM ET)'
    if (progress < 15) return `${progress}% through session. Opening period: Initial balance forming, often choppy with higher volatility. Time multiplier: 1.2x boost.`
    if (progress < 70) return `${progress}% through session. Mid-day period: Lunch doldrums, typically lower volume and activity. Time multiplier: 0.6x penalty during 12:00-1:30 PM ET.`
    return `${progress}% through session. Power hour approaching/active: Increased activity, institutional flows, theta decay acceleration for 0DTE. Time multiplier: 1.3x boost after 3:00 PM ET.`
  }

  const getMomentumTooltip = (state: string): string => {
    switch (state) {
      case 'BullAccel':
        return 'Bullish Acceleration: Price trending up with increasing momentum. Strong upward pressure. Blocks bearish reversal signals (freight train pattern).'
      case 'BullDecel':
        return 'Bullish Deceleration: Price still up but momentum fading. Trend losing steam, potential reversal setup. Boosts bearish reversal signals.'
      case 'BearAccel':
        return 'Bearish Acceleration: Price trending down with increasing momentum. Strong downward pressure. Blocks bullish reversal signals (freight train pattern).'
      case 'BearDecel':
        return 'Bearish Deceleration: Price still down but momentum fading. Trend losing steam, potential reversal setup. Boosts bullish reversal signals.'
      default:
        return 'Momentum state based on price trend direction and acceleration/deceleration.'
    }
  }

  const isReversalSetup = (structure: string | null, momentum: string | null): boolean => {
    if (!structure || !momentum) return false
    // TrendingUp + BullDecel = uptrend fading (reversal setup)
    // TrendingDn + BearDecel = downtrend fading (reversal setup)
    return (structure === 'TrendingUp' && momentum === 'BullDecel') ||
           (structure === 'TrendingDn' && momentum === 'BearDecel')
  }

  const getPriceStructureTooltip = (structure: string, momentum: string | null): string => {
    const isSetup = isReversalSetup(structure, momentum)
    const baseText = structure === 'TrendingUp'
      ? 'Price making higher highs (3+ in last 5 bars).'
      : structure === 'TrendingDn'
      ? 'Price making lower lows (3+ in last 5 bars).'
      : 'Price neither trending up nor down, ranging/choppy.'

    if (isSetup) {
      return `${baseText} ⭐ REVERSAL SETUP: Trend established but momentum fading - ideal conditions for reversal trade. Opinion score +1.0 boost.`
    }
    return baseText
  }

  const formatTimestamp = (timestamp: string) => {
    const date = new Date(timestamp)
    const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
    const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
    return { dateStr, timeStr }
  }

  // Custom dot renderer for chart lines - shows star when condition is "good for trading"
  const renderCustomDot = (checkFn: (value: number) => boolean, color: string) => {
    return (props: any) => {
      const { cx, cy, payload } = props
      const value = props.value
      const isGood = checkFn(value)

      if (isGood) {
        // Render star shape
        const starSize = 8
        const points = []
        for (let i = 0; i < 5; i++) {
          const angle = (Math.PI * 2 * i) / 5 - Math.PI / 2
          const outerX = cx + Math.cos(angle) * starSize
          const outerY = cy + Math.sin(angle) * starSize
          points.push(`${outerX},${outerY}`)

          const innerAngle = angle + Math.PI / 5
          const innerX = cx + Math.cos(innerAngle) * (starSize * 0.4)
          const innerY = cy + Math.sin(innerAngle) * (starSize * 0.4)
          points.push(`${innerX},${innerY}`)
        }

        return (
          <polygon
            points={points.join(' ')}
            fill="#FBBF24"
            stroke="#F59E0B"
            strokeWidth={1}
          />
        )
      }

      // Regular circle dot
      return <circle cx={cx} cy={cy} r={3} fill={color} />
    }
  }

  const handleLegendClick = (dataKey: string) => {
    setVisibleLines(prev => ({
      ...prev,
      [dataKey]: !prev[dataKey as keyof typeof prev]
    }))
  }

  const hasDateRange = dateRange !== null

  // Filter conditions
  const filteredConditions = conditions.filter((condition) => {
    // Filter by date range
    if (dateRange) {
      const start = new Date(dateRange.start + 'T00:00:00Z')
      const end = new Date(dateRange.end + 'T23:59:59.999Z')
      const conditionDate = new Date(condition.timestamp)
      if (conditionDate < start || conditionDate > end) return false
    } else {
      // Default: only show today's conditions
      if (!isToday(condition.timestamp)) return false
    }

    // Filter by search text
    if (searchText) {
      const searchLower = searchText.toLowerCase()
      const matchesSearch =
        condition.ticker?.toLowerCase().includes(searchLower) ||
        condition.momentum_state?.toLowerCase().includes(searchLower) ||
        condition.price_structure?.toLowerCase().includes(searchLower) ||
        condition.source?.toLowerCase().includes(searchLower)
      return matchesSearch
    }

    return true
  })

  // Prepare chart data from filtered conditions
  const chartData = filteredConditions.map(condition => ({
    timestamp: new Date(condition.timestamp).toLocaleTimeString('en-US', {
      hour: 'numeric',
      minute: '2-digit',
      month: 'short',
      day: 'numeric'
    }),
    fullTimestamp: condition.timestamp,
    opinion: condition.opinion_score,
    overextension: condition.overextension || 0,
    volatility: condition.volatility_percentile || 0,
    deviation: condition.price_deviation || 0,
    timeMultiplier: condition.time_multiplier || 1.0,
    ticker: condition.ticker,
    momentum: condition.momentum_state,
    structure: condition.price_structure
  })).reverse() // Reverse so oldest is first (left to right on chart)

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">{hasDateRange ? 'Historical Conditions' : "Today's Conditions"}</h2>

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

      {/* View Tabs */}
      <div className="flex items-center justify-end">
        <Tabs>
          <TabsList>
            <TabsTrigger
              active={activeView === 'chart'}
              onClick={() => setActiveView('chart')}
            >
              Chart
            </TabsTrigger>
            <TabsTrigger
              active={activeView === 'data'}
              onClick={() => setActiveView('data')}
            >
              Data
            </TabsTrigger>
          </TabsList>
        </Tabs>
      </div>

      {/* Filters - only show in Data view */}
      {activeView === 'data' && (
        <div className="flex items-center gap-4 flex-wrap">
          {/* Text Filter */}
          <div className="relative w-64">
            <input
              type="text"
              placeholder="Filter by text..."
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
              className="px-3 py-2 pr-8 bg-card border border-border rounded-md text-sm w-full"
            />
            {searchText && (
              <button
                onClick={() => setSearchText('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 p-1 hover:bg-muted rounded transition-colors"
                aria-label="Clear search"
              >
                <X className="w-4 h-4 text-muted-foreground hover:text-foreground" />
              </button>
            )}
          </div>

          {/* Ticker Filter */}
          <div className="flex items-center gap-2">
            {['MES1', 'MNQ1', 'SPX'].map((ticker) => (
              <button
                key={ticker}
                onClick={() => toggleTicker(ticker)}
                className={cn(
                  "px-3 py-1.5 rounded-md border text-xs font-bold whitespace-nowrap transition-all cursor-pointer",
                  selectedTickers.includes(ticker)
                    ? getTickerStyle(ticker)
                    : "bg-muted/30 text-muted-foreground border-border hover:bg-muted/50"
                )}
              >
                {ticker}
              </button>
            ))}
          </div>
        </div>
      )}

      {loading && conditions.length === 0 ? (
        <Card>
          <CardContent className="flex items-center justify-center h-32">
            <p className="text-muted-foreground">Loading conditions...</p>
          </CardContent>
        </Card>
      ) : filteredConditions.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center h-40 gap-2">
            <p className="text-lg text-muted-foreground text-center">
              No conditions match your filters
            </p>
          </CardContent>
        </Card>
      ) : activeView === 'chart' ? (
        <Card>
          <CardContent className="pt-6">
            <ResponsiveContainer width="100%" height={500}>
              <LineChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#374151" />
                <XAxis
                  dataKey="timestamp"
                  stroke="#9CA3AF"
                  style={{ fontSize: '12px' }}
                />
                <YAxis stroke="#9CA3AF" style={{ fontSize: '12px' }} />
                <ChartTooltip
                  contentStyle={{
                    backgroundColor: '#1F2937',
                    border: '1px solid #374151',
                    borderRadius: '6px',
                    color: '#F3F4F6'
                  }}
                  labelStyle={{ color: '#9CA3AF', marginBottom: '8px' }}
                />
                <Legend
                  wrapperStyle={{ paddingTop: '20px' }}
                  onClick={(e) => {
                    if (e.dataKey) {
                      handleLegendClick(e.dataKey)
                    }
                  }}
                  formatter={(value, entry: any) => {
                    const dataKey = entry.dataKey
                    const isVisible = visibleLines[dataKey as keyof typeof visibleLines]
                    return (
                      <span style={{
                        opacity: isVisible ? 1 : 0.3,
                        cursor: 'pointer'
                      }}>
                        {value}
                      </span>
                    )
                  }}
                />
                <Line
                  type="monotone"
                  dataKey="opinion"
                  stroke="#10B981"
                  strokeWidth={2}
                  dot={{ r: 3 }}
                  name="Opinion Score"
                  hide={!visibleLines.opinion}
                />
                <Line
                  type="monotone"
                  dataKey="overextension"
                  stroke="#A855F7"
                  strokeWidth={2}
                  dot={renderCustomDot((val) => criteria ? val >= criteria.overextension.high_threshold : false, '#A855F7')}
                  name="Overextension"
                  hide={!visibleLines.overextension}
                />
                <Line
                  type="monotone"
                  dataKey="volatility"
                  stroke="#F97316"
                  strokeWidth={2}
                  dot={renderCustomDot((val) => criteria ? val >= criteria.volatility.excellent_threshold : false, '#F97316')}
                  name="Volatility %"
                  hide={!visibleLines.volatility}
                />
                <Line
                  type="monotone"
                  dataKey="deviation"
                  stroke="#06B6D4"
                  strokeWidth={2}
                  dot={renderCustomDot((val) => criteria ? val >= criteria.price_deviation.significant_threshold : false, '#06B6D4')}
                  name="Price Deviation"
                  hide={!visibleLines.deviation}
                />
                <Line
                  type="monotone"
                  dataKey="timeMultiplier"
                  stroke="#FBBF24"
                  strokeWidth={2}
                  dot={{ r: 3 }}
                  name="Time Multiplier"
                  hide={!visibleLines.timeMultiplier}
                />
              </LineChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-2">
          {filteredConditions.map((condition) => {
            const { dateStr, timeStr } = formatTimestamp(condition.timestamp)

            return (
              <div
                key={`${condition.id}-${condition.timestamp}`}
                className={cn(
                  "flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all",
                  "border-l-indigo-500 bg-indigo-500/5"
                )}
              >
                {/* DateTime */}
                <span className="text-xs text-muted-foreground font-mono whitespace-nowrap">
                  {dateStr} {timeStr}
                </span>

                {/* Ticker Badge */}
                <span className={cn(
                  "px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap",
                  getTickerStyle(condition.ticker)
                )}>
                  {condition.ticker}
                </span>

                {/* Opinion Score */}
                <span className={cn(
                  "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                  getOpinionColor(condition.opinion_score)
                )}>
                  Overall Score: {condition.opinion_score.toFixed(1)}
                </span>

                {/* Momentum State */}
                {condition.momentum_state && (
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span className={cn(
                          "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border flex items-center gap-1 cursor-pointer",
                          getMomentumColor(condition.momentum_state)
                        )}>
                          {condition.momentum_state}
                          <Info className="w-3 h-3" />
                        </span>
                      </TooltipTrigger>
                      <TooltipContent className="bg-blue-600 text-white border-blue-700">
                        <p className="max-w-xs">{getMomentumTooltip(condition.momentum_state)}</p>
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                )}

                {/* Price Structure - positioned next to momentum */}
                {condition.price_structure && (
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span className="px-2.5 py-1 rounded-full bg-blue-500/20 border border-blue-500/30 text-xs font-bold whitespace-nowrap text-blue-300 flex items-center gap-1 cursor-pointer">
                          {condition.price_structure}
                          {isReversalSetup(condition.price_structure, condition.momentum_state) && (
                            <Star className="w-3 h-3 fill-yellow-400 text-yellow-400" />
                          )}
                          <Info className="w-3 h-3" />
                        </span>
                      </TooltipTrigger>
                      <TooltipContent className="bg-blue-600 text-white border-blue-700">
                        <p className="max-w-xs">{getPriceStructureTooltip(condition.price_structure, condition.momentum_state)}</p>
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                )}

                {/* Overextension */}
                {condition.overextension !== null && (
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span className="px-2.5 py-1 rounded-full bg-purple-500/20 border border-purple-500/30 text-xs font-mono font-bold whitespace-nowrap text-purple-300 flex items-center gap-1 cursor-pointer">
                          Overextension: {condition.overextension.toFixed(1)}
                          {isOverextensionGoodForTrading(condition.overextension) && (
                            <Star className="w-3 h-3 fill-yellow-400 text-yellow-400" />
                          )}
                          <Info className="w-3 h-3" />
                        </span>
                      </TooltipTrigger>
                      <TooltipContent className="bg-blue-600 text-white border-blue-700">
                        <p className="max-w-xs">
                          EMA distance in ATR units. Higher values indicate more stretched conditions (rubber band effect).
                          {criteria && ` ≥${criteria.overextension.high_threshold} is good for reversals.`}
                        </p>
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                )}

                {/* Volatility Percentile */}
                {condition.volatility_percentile !== null && (
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span className="px-2.5 py-1 rounded-full bg-orange-500/20 border border-orange-500/30 text-xs font-mono font-bold whitespace-nowrap text-orange-300 flex items-center gap-1 cursor-pointer">
                          Volatility: {condition.volatility_percentile}%
                          {isVolatilityGoodForTrading(condition.volatility_percentile) && (
                            <Star className="w-3 h-3 fill-yellow-400 text-yellow-400" />
                          )}
                          <Info className="w-3 h-3" />
                        </span>
                      </TooltipTrigger>
                      <TooltipContent className="bg-blue-600 text-white border-blue-700">
                        <p className="max-w-xs">
                          ATR percentile ranking (0-100%). Higher volatility needed for 0DTE to pay.
                          {criteria && ` ≥${criteria.volatility.excellent_threshold}% is excellent, <${criteria.volatility.min_percentile}% blocks trades.`}
                        </p>
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                )}

                {/* Price Deviation */}
                {condition.price_deviation !== null && (
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span className="px-2.5 py-1 rounded-full bg-cyan-500/20 border border-cyan-500/30 text-xs font-mono font-bold whitespace-nowrap text-cyan-300 flex items-center gap-1 cursor-pointer">
                          Price Deviation: {condition.price_deviation.toFixed(1)}
                          {isPriceDeviationGoodForTrading(condition.price_deviation) && (
                            <Star className="w-3 h-3 fill-yellow-400 text-yellow-400" />
                          )}
                          <Info className="w-3 h-3" />
                        </span>
                      </TooltipTrigger>
                      <TooltipContent className="bg-blue-600 text-white border-blue-700">
                        <p className="max-w-xs">
                          Price distance from fast EMA in ATR units. Shows how far price has strayed from mean.
                          {criteria && ` ≥${criteria.price_deviation.significant_threshold} suggests snap-back potential.`}
                        </p>
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                )}

                {/* Volume Surge */}
                {condition.volume_surge && (
                  <span className="px-2.5 py-1 rounded-full bg-pink-500/20 border border-pink-500/30 text-xs font-bold whitespace-nowrap text-pink-300">
                    📈 Vol Surge
                  </span>
                )}

                {/* Session Progress */}
                {condition.session_progress !== null && (
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span className="text-xs text-muted-foreground font-mono ml-auto flex items-center gap-1 cursor-pointer">
                          {getSessionLabel(condition.session_progress)}
                          <Info className="w-3 h-3" />
                        </span>
                      </TooltipTrigger>
                      <TooltipContent className="bg-blue-600 text-white border-blue-700">
                        <p className="max-w-xs">{getSessionTooltip(condition.session_progress)}</p>
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
