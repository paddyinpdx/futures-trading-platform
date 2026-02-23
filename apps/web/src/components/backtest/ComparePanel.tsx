// dprint-ignore-file
import { useMemo } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Loader2 } from 'lucide-react'
import type { RunSlot } from '@/types/backtest'

interface ComparePanelProps {
  runs: RunSlot[]
  selectedDay: string
}

type MetricRow = {
  label: string
  values: (string | number | null)[]
  format: 'number' | 'pct' | 'dollars' | 'points' | 'ratio'
  higherIsBetter: boolean
}

export function ComparePanel({ runs, selectedDay }: ComparePanelProps) {
  const metrics = useMemo(() => {
    const rows: MetricRow[] = []

    const getStats = (slot: RunSlot) => {
      const result = slot.result
      if (!result) return null

      // If a specific day is selected, use that day's stats
      if (selectedDay !== 'all' && result.daily_results) {
        const dayResult = result.daily_results.find(d => d.date === selectedDay)
        if (!dayResult) return null
        const dayEquity = result.equity_metrics?.[selectedDay]
        return {
          trades: dayResult.trades,
          wins: dayResult.wins,
          losses: dayResult.losses,
          winRate: dayResult.win_rate ?? 0,
          points: dayResult.points || 0,
          pnl: dayResult.pnl_dollars,
          profitFactor: null as number | null,
          maxDrawdown: dayEquity?.max_drawdown ?? null,
          maxDrawdownPoints: dayEquity?.max_drawdown_points ?? null,
          maxProfit: dayEquity?.max_profit ?? null,
          maxProfitPoints: dayEquity?.max_profit_points ?? null,
        }
      }

      const aggregate = result.equity_metrics?.['_aggregate']
      return {
        trades: result.total_trades,
        wins: result.wins,
        losses: result.losses,
        winRate: result.win_rate,
        points: result.total_points,
        pnl: result.total_pnl_dollars,
        profitFactor: result.profit_factor ?? null,
        maxDrawdown: aggregate?.max_drawdown ?? null,
        maxDrawdownPoints: aggregate?.max_drawdown_points ?? null,
        maxProfit: aggregate?.max_profit ?? null,
        maxProfitPoints: aggregate?.max_profit_points ?? null,
      }
    }

    const allStats = runs.map(getStats)

    rows.push({
      label: 'Trades',
      values: allStats.map(s => s?.trades ?? null),
      format: 'number',
      higherIsBetter: false, // neutral
    })
    rows.push({
      label: 'Win Rate',
      values: allStats.map(s => s?.winRate ?? null),
      format: 'pct',
      higherIsBetter: true,
    })
    rows.push({
      label: 'Total Points',
      values: allStats.map(s => s?.points ?? null),
      format: 'points',
      higherIsBetter: true,
    })
    rows.push({
      label: 'Total P&L',
      values: allStats.map(s => s?.pnl ?? null),
      format: 'dollars',
      higherIsBetter: true,
    })
    rows.push({
      label: 'Profit Factor',
      values: allStats.map(s => s?.profitFactor ?? null),
      format: 'ratio',
      higherIsBetter: true,
    })
    rows.push({
      label: 'Peak Profit',
      values: allStats.map(s => s?.maxProfit ?? null),
      format: 'dollars',
      higherIsBetter: true,
    })
    rows.push({
      label: 'Max Drawdown',
      values: allStats.map(s => s?.maxDrawdown ?? null),
      format: 'dollars',
      higherIsBetter: false, // less negative is better, but handled below
    })

    return rows
  }, [runs, selectedDay])

  const formatValue = (value: string | number | null, format: MetricRow['format']): string => {
    if (value === null || value === undefined) return '—'
    const num = typeof value === 'string' ? parseFloat(value) : value
    if (isNaN(num)) return '—'
    switch (format) {
      case 'number': return num.toFixed(0)
      case 'pct': return `${num.toFixed(0)}%`
      case 'dollars': return `${num >= 0 ? '+' : ''}$${num.toFixed(0)}`
      case 'points': return `${num >= 0 ? '+' : ''}${num.toFixed(1)}`
      case 'ratio': return num.toFixed(2)
    }
  }

  const getBestIndex = (row: MetricRow): number | null => {
    const nums = row.values.map(v => {
      if (v === null || v === undefined) return null
      const n = typeof v === 'string' ? parseFloat(v) : v
      return isNaN(n) ? null : n
    })

    const validNums = nums.filter((n): n is number => n !== null)
    if (validNums.length < 2) return null

    // For "Trades" row, there's no "best" — skip highlighting
    if (row.label === 'Trades') return null

    // For Max Drawdown, closer to 0 is better (less negative)
    let bestVal: number
    if (row.label === 'Max Drawdown') {
      bestVal = Math.max(...validNums) // least negative
    } else if (row.higherIsBetter) {
      bestVal = Math.max(...validNums)
    } else {
      bestVal = Math.min(...validNums)
    }

    // Only highlight if there's a meaningful difference
    const allSame = validNums.every(n => n === bestVal)
    if (allSame) return null

    return nums.indexOf(bestVal)
  }

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm font-medium">
          Run Comparison {selectedDay !== 'all' ? `(${selectedDay})` : '(All Days)'}
        </CardTitle>
      </CardHeader>
      <CardContent className="pt-0">
        <div className="rounded border overflow-auto">
          <table className="w-full text-sm">
            <thead className="bg-muted/50 text-muted-foreground text-xs">
              <tr>
                <th className="p-2 text-left min-w-[120px]">Metric</th>
                {runs.map((slot, i) => (
                  <th key={i} className="p-2 text-right min-w-[100px]">
                    {slot.label}
                    {slot.status === 'running' && (
                      <Loader2 className="w-3 h-3 animate-spin inline-block ml-1" />
                    )}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {metrics.map((row) => {
                const bestIdx = getBestIndex(row)
                return (
                  <tr key={row.label} className="border-t">
                    <td className="p-2 font-medium text-muted-foreground">{row.label}</td>
                    {row.values.map((val, i) => {
                      const isBest = bestIdx === i
                      return (
                        <td
                          key={i}
                          className={`p-2 text-right font-mono ${
                            isBest ? 'text-green-400 font-bold' : ''
                          }`}
                        >
                          {runs[i].status === 'running' ? (
                            <span className="text-muted-foreground">...</span>
                          ) : runs[i].status === 'error' ? (
                            <span className="text-red-400">err</span>
                          ) : (
                            formatValue(val, row.format)
                          )}
                        </td>
                      )
                    })}
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  )
}
