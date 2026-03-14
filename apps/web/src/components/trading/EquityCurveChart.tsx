import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { memo, useCallback, useMemo } from 'react'
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip as ChartTooltip,
  XAxis,
  YAxis,
} from 'recharts'

/** Max data points to render — keeps SVG lightweight. */
const MAX_CHART_POINTS = 300

interface EquityCurvePoint {
  ts: number
  time: string
  equity: number
}

/**
 * Downsample an array to at most `maxPoints` using simple stride-based
 * selection.  Always preserves the first and last points so the chart
 * endpoints are accurate.
 */
function downsample(data: EquityCurvePoint[], maxPoints: number): EquityCurvePoint[] {
  if (data.length <= maxPoints) return data

  const result: EquityCurvePoint[] = [data[0]]
  const stride = (data.length - 1) / (maxPoints - 1)

  for (let i = 1; i < maxPoints - 1; i++) {
    result.push(data[Math.round(i * stride)])
  }

  result.push(data[data.length - 1])
  return result
}

// Stable style objects — never re-created across renders
const TOOLTIP_CONTENT_STYLE = {
  backgroundColor: '#1F2937',
  border: '1px solid #374151',
  borderRadius: '6px',
  color: '#F3F4F6',
} as const

const TOOLTIP_LABEL_STYLE = { color: '#9CA3AF', marginBottom: '4px' } as const
const AXIS_STYLE = { fontSize: '11px' } as const

interface EquityCurveChartProps {
  /** Raw equity curve from the stats API: [timestamp_ms, cumulative_equity][] */
  equityCurve: [number, number][]
  /** When true, renders without Card wrapper (used inside ChartsPanel) */
  embedded?: boolean
}

/**
 * Memoised equity curve chart.
 *
 * Only re-renders when the `equityCurve` data reference changes (i.e. when
 * stats are re-fetched), NOT on every Dashboard re-render caused by P&L
 * WebSocket updates.
 */
export const EquityCurveChart = memo(function EquityCurveChart({
  equityCurve,
  embedded,
}: EquityCurveChartProps) {
  // Transform + downsample for rendering
  const chartData = useMemo(() => {
    if (!equityCurve || equityCurve.length === 0) return []

    const full = equityCurve.map(([ts, equity]) => ({
      ts,
      time: new Date(ts).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' }),
      equity: Math.round(equity * 100) / 100,
    }))

    return downsample(full, MAX_CHART_POINTS)
  }, [equityCurve])

  // Stable callbacks — avoids recharts seeing "new props" every render
  const yTickFormatter = useCallback((v: number) => `$${v}`, [])

  const tooltipLabelFormatter = useCallback(
    // eslint-disable-next-line @typescript-eslint/no-explicit-any -- recharts Tooltip callback types are loosely typed
    (_label: string, payload: readonly any[]) => {
      const ts = payload?.[0]?.payload?.ts
      if (ts) {
        return new Date(ts).toLocaleTimeString('en-US', {
          hour: 'numeric',
          minute: '2-digit',
          second: '2-digit',
        })
      }
      return _label
    },
    [],
  )

  const tooltipFormatter = useCallback(
    // eslint-disable-next-line @typescript-eslint/no-explicit-any -- recharts Tooltip callback types are loosely typed
    (value: any) => [`$${Number(value).toFixed(2)}`, 'Equity'] as [string, string],
    [],
  )

  if (chartData.length === 0) return null

  const chart = (
    <ResponsiveContainer width='100%' height={250}>
      <AreaChart data={chartData}>
        <CartesianGrid strokeDasharray='3 3' stroke='#374151' />
        <XAxis
          dataKey='time'
          stroke='#9CA3AF'
          style={AXIS_STYLE}
          interval='preserveStartEnd'
        />
        <YAxis
          stroke='#9CA3AF'
          style={AXIS_STYLE}
          tickFormatter={yTickFormatter}
        />
        <ChartTooltip
          contentStyle={TOOLTIP_CONTENT_STYLE}
          labelStyle={TOOLTIP_LABEL_STYLE}
          labelFormatter={tooltipLabelFormatter}
          formatter={tooltipFormatter}
        />
        <ReferenceLine y={0} stroke='#6B7280' strokeDasharray='3 3' />
        <defs>
          <linearGradient id='equityGradient' x1='0' y1='0' x2='0' y2='1'>
            <stop offset='5%' stopColor='#3B82F6' stopOpacity={0.3} />
            <stop offset='95%' stopColor='#3B82F6' stopOpacity={0} />
          </linearGradient>
        </defs>
        <Area
          type='monotone'
          dataKey='equity'
          stroke='#3B82F6'
          strokeWidth={2}
          fill='url(#equityGradient)'
        />
      </AreaChart>
    </ResponsiveContainer>
  )

  if (embedded) return chart

  return (
    <Card>
      <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
        <CardTitle className='text-sm font-medium'>Equity Curve</CardTitle>
      </CardHeader>
      <CardContent>
        {chart}
      </CardContent>
    </Card>
  )
})
