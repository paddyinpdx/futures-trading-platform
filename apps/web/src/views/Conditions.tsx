import { api } from '@/api/client'
import type { Condition } from '@/api/types'
import { UploadModal } from '@/components/common/UploadModal'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn, formatDateForTitle } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import { Info, Star, Upload, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip as ChartTooltip,
  XAxis,
  YAxis,
} from 'recharts'

interface ConditionsCriteria {
  volatility: { excellent_threshold: number }
  overextension: { high_threshold: number; extreme_threshold: number }
  opinion_score: { prime_threshold: number; developing_threshold: number; weak_threshold: number }
  price_deviation: { significant_threshold: number }
}

export function Conditions() {
  const { globalDate, setGlobalDate } = useSystemStore()
  const [conditions, setConditions] = useState<Condition[]>([])
  const [loading, setLoading] = useState(true)
  const [criteria, setCriteria] = useState<ConditionsCriteria | null>(null)
  const [searchText, setSearchText] = useState('')
  const [activeView, setActiveView] = useState<'chart' | 'data'>('data')
  const [showUpload, setShowUpload] = useState(false)
  const [visibleLines, setVisibleLines] = useState({
    opinion: true,
    overextension: true,
    deviation: true,
    timeMultiplier: true,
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
        // Fetch MES1 conditions (used for SPX trade alert qualification)
        const conditionsData = await api.getConditions('MES1', 1000)
        setConditions(conditionsData.map(c => ({ ...c, ticker: 'MES1' })))
      } catch (error) {
        console.error('Failed to fetch conditions:', error)
      } finally {
        setLoading(false)
      }
    }

    fetchData()
  }, [globalDate])

  // Helper to check if item matches the selected global date
  const isSelectedDate = (timestamp: string) => {
    const itemDate = new Date(timestamp)
    const selectedDate = new Date(globalDate + 'T12:00:00') // Add time to avoid timezone issues
    return (
      itemDate.getDate() === selectedDate.getDate()
      && itemDate.getMonth() === selectedDate.getMonth()
      && itemDate.getFullYear() === selectedDate.getFullYear()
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

  // Check if conditions are "good for trading" based on criteria from trade alert qualifier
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
    if (progress < 15) {
      return `${progress}% through session. Opening period: Initial balance forming, often choppy with higher volatility. Time multiplier: 1.2x boost.`
    }
    if (progress < 70) {
      return `${progress}% through session. Mid-day period: Lunch doldrums, typically lower volume and activity. Time multiplier: 0.6x penalty during 12:00-1:30 PM ET.`
    }
    return `${progress}% through session. Power hour approaching/active: Increased activity, institutional flows. Time multiplier: 1.3x boost after 3:00 PM ET.`
  }

  const getMomentumTooltip = (state: string): string => {
    switch (state) {
      case 'BullAccel':
        return 'Bullish Acceleration: Price trending up with increasing momentum. Strong upward pressure. Blocks bearish reversal alerts (freight train pattern).'
      case 'BullDecel':
        return 'Bullish Deceleration: Price still up but momentum fading. Trend losing steam, potential reversal setup. Boosts bearish reversal alerts.'
      case 'BearAccel':
        return 'Bearish Acceleration: Price trending down with increasing momentum. Strong downward pressure. Blocks bullish reversal alerts (freight train pattern).'
      case 'BearDecel':
        return 'Bearish Deceleration: Price still down but momentum fading. Trend losing steam, potential reversal setup. Boosts bullish reversal alerts.'
      default:
        return 'Momentum state based on price trend direction and acceleration/deceleration.'
    }
  }

  const isReversalSetup = (structure: string | null, momentum: string | null): boolean => {
    if (!structure || !momentum) return false
    // TrendingUp + BullDecel = uptrend fading (reversal setup)
    // TrendingDn + BearDecel = downtrend fading (reversal setup)
    return (structure === 'TrendingUp' && momentum === 'BullDecel')
      || (structure === 'TrendingDn' && momentum === 'BearDecel')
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
  // eslint-disable-next-line @typescript-eslint/no-explicit-any -- recharts dot prop has strict internal types
  const renderCustomDot = (checkFn: (value: number) => boolean, color: string): any => {
    return (
      props: { cx: number; cy: number; value: number; payload?: Record<string, unknown> },
    ) => {
      const { cx, cy } = props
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
            fill='#FBBF24'
            stroke='#F59E0B'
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
      [dataKey]: !prev[dataKey as keyof typeof prev],
    }))
  }

  // Filter conditions to selected global date
  const filteredConditions = conditions.filter((condition) => {
    // Filter by global date
    if (!isSelectedDate(condition.timestamp)) return false

    // Filter by search text
    if (searchText) {
      const searchLower = searchText.toLowerCase()
      const matchesSearch = condition.ticker?.toLowerCase().includes(searchLower)
        || condition.momentum_state?.toLowerCase().includes(searchLower)
        || condition.price_structure?.toLowerCase().includes(searchLower)
        || condition.source?.toLowerCase().includes(searchLower)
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
      day: 'numeric',
    }),
    fullTimestamp: condition.timestamp,
    opinion: condition.opinion_score,
    overextension: condition.overextension || 0,
    volatility: condition.volatility_percentile || 0,
    deviation: condition.price_deviation || 0,
    timeMultiplier: condition.time_multiplier || 1.0,
    ticker: condition.ticker,
    momentum: condition.momentum_state,
    structure: condition.price_structure,
  })).reverse() // Reverse so oldest is first (left to right on chart)

  return (
    <div className='space-y-4'>
      {/* Header */}
      <div className='flex items-center justify-between'>
        <div>
          <h2 className='text-2xl font-bold'>Conditions for {formatDateForTitle(globalDate)}</h2>
          <p className='text-sm text-muted-foreground mt-1'>
            Market conditions from the 5m MES1 chart
          </p>
        </div>
        <Button
          variant='outline'
          size='sm'
          onClick={() => setShowUpload(true)}
          title='Upload CSV'
        >
          <Upload className='w-4 h-4' />
        </Button>
      </div>

      {/* View Tabs */}
      <div className='flex items-center justify-end'>
        <Tabs>
          <TabsList>
            <TabsTrigger
              active={activeView === 'data'}
              onClick={() => setActiveView('data')}
            >
              Data
            </TabsTrigger>
            <TabsTrigger
              active={activeView === 'chart'}
              onClick={() => setActiveView('chart')}
            >
              Chart
            </TabsTrigger>
          </TabsList>
        </Tabs>
      </div>

      {/* Filters - only show in Data view */}
      {activeView === 'data' && (
        <div className='flex items-center gap-4 flex-wrap'>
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
      )}

      {loading && conditions.length === 0
        ? (
          <Card>
            <CardContent className='flex items-center justify-center h-32'>
              <p className='text-muted-foreground'>Loading conditions...</p>
            </CardContent>
          </Card>
        )
        : filteredConditions.length === 0
        ? (
          <Card>
            <CardContent className='flex flex-col items-center justify-center h-40 gap-2'>
              <p className='text-lg text-muted-foreground text-center'>
                No conditions match your filters
              </p>
            </CardContent>
          </Card>
        )
        : activeView === 'chart'
        ? (
          <Card>
            <CardContent className='pt-6'>
              <ResponsiveContainer width='100%' height={500}>
                <LineChart data={chartData}>
                  <CartesianGrid strokeDasharray='3 3' stroke='#374151' />
                  <XAxis
                    dataKey='timestamp'
                    stroke='#9CA3AF'
                    style={{ fontSize: '12px' }}
                  />
                  <YAxis stroke='#9CA3AF' style={{ fontSize: '12px' }} />
                  <ChartTooltip
                    contentStyle={{
                      backgroundColor: '#1F2937',
                      border: '1px solid #374151',
                      borderRadius: '6px',
                      color: '#F3F4F6',
                    }}
                    labelStyle={{ color: '#9CA3AF', marginBottom: '8px' }}
                  />
                  <Legend
                    wrapperStyle={{ paddingTop: '20px' }}
                    onClick={(e) => {
                      if (e.dataKey) {
                        handleLegendClick(String(e.dataKey))
                      }
                    }}
                    // eslint-disable-next-line @typescript-eslint/no-explicit-any -- recharts Legend formatter types are loosely defined
                    formatter={(value: any, entry: any) => {
                      const dataKey = entry.dataKey as string | undefined
                      const isVisible = visibleLines[dataKey as keyof typeof visibleLines]
                      return (
                        <span
                          style={{
                            opacity: isVisible ? 1 : 0.3,
                            cursor: 'pointer',
                          }}
                        >
                          {value}
                        </span>
                      )
                    }}
                  />
                  <Line
                    type='monotone'
                    dataKey='opinion'
                    stroke='#10B981'
                    strokeWidth={2}
                    dot={{ r: 3 }}
                    name='Opinion Score'
                    hide={!visibleLines.opinion}
                  />
                  <Line
                    type='monotone'
                    dataKey='overextension'
                    stroke='#A855F7'
                    strokeWidth={2}
                    dot={renderCustomDot(
                      (val) => criteria ? val >= criteria.overextension.high_threshold : false,
                      '#A855F7',
                    )}
                    name='Overextension'
                    hide={!visibleLines.overextension}
                  />
                  <Line
                    type='monotone'
                    dataKey='deviation'
                    stroke='#06B6D4'
                    strokeWidth={2}
                    dot={renderCustomDot(
                      (val) =>
                        criteria ? val >= criteria.price_deviation.significant_threshold : false,
                      '#06B6D4',
                    )}
                    name='Price Deviation'
                    hide={!visibleLines.deviation}
                  />
                  <Line
                    type='monotone'
                    dataKey='timeMultiplier'
                    stroke='#FBBF24'
                    strokeWidth={2}
                    dot={{ r: 3 }}
                    name='Time Multiplier'
                    hide={!visibleLines.timeMultiplier}
                  />
                </LineChart>
              </ResponsiveContainer>

              {/* Volatility Chart - Separate due to different scale (0-100) */}
              <div className='mt-6'>
                <h3 className='text-lg font-semibold mb-3'>Volatility Percentile</h3>
                <ResponsiveContainer width='100%' height={300}>
                  <LineChart data={chartData}>
                    <CartesianGrid strokeDasharray='3 3' stroke='#374151' />
                    <XAxis
                      dataKey='timestamp'
                      stroke='#9CA3AF'
                      style={{ fontSize: '12px' }}
                    />
                    <YAxis stroke='#9CA3AF' style={{ fontSize: '12px' }} domain={[0, 100]} />
                    <ChartTooltip
                      contentStyle={{
                        backgroundColor: '#1F2937',
                        border: '1px solid #374151',
                        borderRadius: '6px',
                        color: '#F3F4F6',
                      }}
                      labelStyle={{ color: '#9CA3AF', marginBottom: '8px' }}
                    />
                    <Line
                      type='monotone'
                      dataKey='volatility'
                      stroke='#F97316'
                      strokeWidth={2}
                      dot={renderCustomDot(
                        (val) => criteria ? val >= criteria.volatility.excellent_threshold : false,
                        '#F97316',
                      )}
                      name='Volatility %'
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </CardContent>
          </Card>
        )
        : (
          <div className='space-y-2'>
            {filteredConditions.map((condition) => {
              const { dateStr, timeStr } = formatTimestamp(condition.timestamp)

              return (
                <div
                  key={`${condition.id}-${condition.timestamp}`}
                  className={cn(
                    'flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all',
                    'border-l-indigo-500 bg-indigo-500/5',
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
                      getTickerStyle(condition.ticker),
                    )}
                  >
                    {condition.ticker}
                  </span>

                  {/* Opinion Score */}
                  <span
                    className={cn(
                      'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
                      getOpinionColor(condition.opinion_score),
                    )}
                  >
                    Overall Score: {condition.opinion_score.toFixed(1)}
                  </span>

                  {/* Momentum State */}
                  {condition.momentum_state && (
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span
                            className={cn(
                              'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border flex items-center gap-1 cursor-pointer',
                              getMomentumColor(condition.momentum_state),
                            )}
                          >
                            {condition.momentum_state}
                            <Info className='w-3 h-3' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-700'>
                          <p className='max-w-xs'>{getMomentumTooltip(condition.momentum_state)}</p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  )}

                  {/* Price Structure - positioned next to momentum */}
                  {condition.price_structure && (
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='px-2.5 py-1 rounded-full bg-blue-500/20 border border-blue-500/30 text-xs font-bold whitespace-nowrap text-blue-300 flex items-center gap-1 cursor-pointer'>
                            {condition.price_structure}
                            {isReversalSetup(condition.price_structure, condition.momentum_state)
                              && <Star className='w-3 h-3 fill-yellow-400 text-yellow-400' />}
                            <Info className='w-3 h-3' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-700'>
                          <p className='max-w-xs'>
                            {getPriceStructureTooltip(
                              condition.price_structure,
                              condition.momentum_state,
                            )}
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  )}

                  {/* Overextension */}
                  {condition.overextension !== null && (
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='px-2.5 py-1 rounded-full bg-purple-500/20 border border-purple-500/30 text-xs font-mono font-bold whitespace-nowrap text-purple-300 flex items-center gap-1 cursor-pointer'>
                            Overextension: {condition.overextension.toFixed(1)}
                            {isOverextensionGoodForTrading(condition.overextension) && (
                              <Star className='w-3 h-3 fill-yellow-400 text-yellow-400' />
                            )}
                            <Info className='w-3 h-3' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-700'>
                          <p className='max-w-xs'>
                            EMA distance in ATR units. Higher values indicate more stretched
                            conditions (rubber band effect).
                            {criteria
                              && ` ≥${criteria.overextension.high_threshold} is good for reversals.`}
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
                          <span className='px-2.5 py-1 rounded-full bg-orange-500/20 border border-orange-500/30 text-xs font-mono font-bold whitespace-nowrap text-orange-300 flex items-center gap-1 cursor-pointer'>
                            Volatility: {condition.volatility_percentile}%
                            {isVolatilityGoodForTrading(condition.volatility_percentile) && (
                              <Star className='w-3 h-3 fill-yellow-400 text-yellow-400' />
                            )}
                            <Info className='w-3 h-3' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-700'>
                          <p className='max-w-xs'>
                            ATR percentile ranking (0-100%). Higher volatility means bigger moves
                            and more trading opportunities.
                            {criteria
                              && ` ≥${criteria.volatility.excellent_threshold}% is excellent.`}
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
                          <span className='px-2.5 py-1 rounded-full bg-cyan-500/20 border border-cyan-500/30 text-xs font-mono font-bold whitespace-nowrap text-cyan-300 flex items-center gap-1 cursor-pointer'>
                            Price Deviation: {condition.price_deviation.toFixed(1)}
                            {isPriceDeviationGoodForTrading(condition.price_deviation) && (
                              <Star className='w-3 h-3 fill-yellow-400 text-yellow-400' />
                            )}
                            <Info className='w-3 h-3' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-700'>
                          <p className='max-w-xs'>
                            Price distance from fast EMA in ATR units. Shows how far price has
                            strayed from mean.
                            {criteria
                              && ` ≥${criteria.price_deviation.significant_threshold} suggests snap-back potential.`}
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  )}

                  {/* Volume Surge */}
                  {condition.volume_surge && (
                    <span className='px-2.5 py-1 rounded-full bg-pink-500/20 border border-pink-500/30 text-xs font-bold whitespace-nowrap text-pink-300'>
                      📈 Vol Surge
                    </span>
                  )}

                  {/* Session Progress */}
                  {condition.session_progress !== null && (
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='text-xs text-muted-foreground font-mono ml-auto flex items-center gap-1 cursor-pointer'>
                            {getSessionLabel(condition.session_progress)}
                            <Info className='w-3 h-3' />
                          </span>
                        </TooltipTrigger>
                        <TooltipContent className='bg-blue-600 text-white border-blue-700'>
                          <p className='max-w-xs'>
                            {getSessionTooltip(condition.session_progress)}
                          </p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  )}
                </div>
              )
            })}
          </div>
        )}

      {/* Upload Modal */}
      <UploadModal
        open={showUpload}
        onOpenChange={setShowUpload}
        dataType='conditions'
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
    </div>
  )
}
