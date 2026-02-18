import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { ALERT_TYPE_MAP } from '@/utils/alertTypes'

interface SourcePerformance {
  count: number
  wins: number
  losses: number
  win_rate: number
  total_pnl: number
  avg_pnl: number
  total_points: number
  avg_points: number
}

interface SourcePerformanceCardProps {
  data: Record<string, SourcePerformance>
  onSourceSelect?: (source: string | null) => void
  selectedSource?: string | null
}

export function SourcePerformanceCard(
  { data, onSourceSelect, selectedSource }: SourcePerformanceCardProps,
) {
  const entries = Object.entries(data)
  if (entries.length === 0) return null

  const sorted = [...entries].sort(([, a], [, b]) => b.total_pnl - a.total_pnl)

  // Find best performer and biggest drag
  const bestSource = sorted[0][1].total_pnl > 0 ? sorted[0][0] : null
  const worstSource = sorted[sorted.length - 1][1].total_pnl < 0
    ? sorted[sorted.length - 1][0]
    : null

  // Find anomalies: high win rate but negative P&L
  const anomalies = new Set(
    entries
      .filter(([, s]) => s.win_rate > 60 && s.total_pnl < 0 && s.count >= 2)
      .map(([source]) => source),
  )

  return (
    <Card>
      <CardHeader className='pb-3'>
        <CardTitle className='text-base'>Source Performance</CardTitle>
      </CardHeader>
      <CardContent>
        <div className='space-y-1'>
          {/* Header row */}
          <div className='grid grid-cols-[1fr_60px_80px_70px_80px_90px] gap-2 text-xs text-muted-foreground px-3 pb-1'>
            <span>Source</span>
            <span className='text-right'>Count</span>
            <span className='text-right'>W / L</span>
            <span className='text-right'>Win %</span>
            <span className='text-right'>Points</span>
            <span className='text-right'>P&L</span>
          </div>
          {sorted.map(([source, stats]) => {
            const info = ALERT_TYPE_MAP[source.toUpperCase()]
            const icon = info?.icon ?? '📢'
            const textColor = info?.textColor ?? 'text-slate-400'
            const isSelected = selectedSource === source

            return (
              <div
                key={source}
                className={`grid grid-cols-[1fr_60px_80px_70px_80px_90px] gap-2 items-center p-3 rounded transition-colors ${
                  isSelected ? 'bg-blue-500/20 ring-1 ring-blue-500/40' : 'bg-muted/30'
                } ${onSourceSelect ? 'cursor-pointer hover:bg-muted/50' : ''}`}
                onClick={() => onSourceSelect?.(isSelected ? null : source)}
              >
                <div className='flex items-center gap-2'>
                  <span className={textColor}>
                    {icon} {source}
                  </span>
                  {source === bestSource && (
                    <Badge
                      variant='outline'
                      className='text-[10px] px-1.5 py-0 border-green-500/50 text-green-500'
                    >
                      Top
                    </Badge>
                  )}
                  {source === worstSource && (
                    <Badge
                      variant='outline'
                      className='text-[10px] px-1.5 py-0 border-red-500/50 text-red-500'
                    >
                      Drag
                    </Badge>
                  )}
                  {anomalies.has(source) && (
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger>
                          <Badge
                            variant='outline'
                            className='text-[10px] px-1.5 py-0 border-amber-500/50 text-amber-500'
                          >
                            Anomaly
                          </Badge>
                        </TooltipTrigger>
                        <TooltipContent>
                          <p>Wins often but losses outweigh wins</p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  )}
                </div>
                <span className='text-right text-sm'>{stats.count}</span>
                <span className='text-right text-sm'>
                  {stats.wins} / {stats.losses}
                </span>
                <span className='text-right text-sm'>{stats.win_rate.toFixed(0)}%</span>
                <span
                  className={`text-right text-sm ${
                    stats.total_points >= 0 ? 'text-green-500' : 'text-red-500'
                  }`}
                >
                  {stats.total_points >= 0 ? '+' : ''}
                  {stats.total_points.toFixed(1)}
                </span>
                <span
                  className={`text-right font-bold text-sm ${
                    stats.total_pnl >= 0 ? 'text-green-500' : 'text-red-500'
                  }`}
                >
                  {stats.total_pnl >= 0 ? '+' : ''}${stats.total_pnl.toFixed(0)}
                </span>
              </div>
            )
          })}
        </div>
      </CardContent>
    </Card>
  )
}
