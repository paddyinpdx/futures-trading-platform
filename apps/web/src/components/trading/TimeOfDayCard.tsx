import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useCallback, useEffect, useRef, useState } from 'react'

interface TimeOfDayStats {
  count: number
  wins: number
  win_rate: number
  total_pnl: number
  avg_pnl: number
  total_points: number
  avg_points: number
  by_source?: Record<string, number>
}

interface TimeOfDayCardProps {
  data: Record<string, TimeOfDayStats>
  filterLabel?: string | null
}

export function TimeOfDayCard({ data, filterLabel }: TimeOfDayCardProps) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const [canScrollDown, setCanScrollDown] = useState(false)

  const checkScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    setCanScrollDown(el.scrollHeight - el.scrollTop - el.clientHeight > 8)
  }, [])

  useEffect(() => {
    checkScroll()
  }, [data, checkScroll])

  const entries = Object.entries(data)
  if (entries.length === 0) return null

  // Sort chronologically by hour
  const sorted = [...entries].sort(([a], [b]) => a.localeCompare(b))

  // Find max absolute P&L for relative bar scaling
  const maxAbsPnl = Math.max(...entries.map(([, s]) => Math.abs(s.total_pnl)), 1)

  // Find best and worst hours
  const byPnl = [...entries].sort(([, a], [, b]) => b.total_pnl - a.total_pnl)
  const bestHour = byPnl[0][1].total_pnl > 0 ? byPnl[0][0] : null
  const worstHour = byPnl[byPnl.length - 1][1].total_pnl < 0 ? byPnl[byPnl.length - 1][0] : null

  return (
    <Card>
      <CardHeader className='pb-3'>
        <CardTitle className='text-base flex items-center gap-2'>
          Time of Day
          {filterLabel && (
            <Badge
              variant='outline'
              className='text-xs px-1.5 py-0 border-blue-500/50 text-blue-400 font-normal'
            >
              {filterLabel}
            </Badge>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className='relative'>
          <div
            ref={scrollRef}
            onScroll={checkScroll}
            className='space-y-1 max-h-[500px] overflow-y-auto'
          >
            {/* Header row */}
            <div className='grid grid-cols-[70px_50px_1fr_60px_70px_90px_80px] gap-2 text-xs text-muted-foreground px-3 pb-1'>
              <span>Hour</span>
              <span className='text-center'>Count</span>
              <span>Sources</span>
              <span className='text-right'>Win %</span>
              <span className='text-right'>Points</span>
              <span className='text-right'>P&L</span>
              <span />
            </div>
            {sorted.map(([hour, stats]) => {
              const barWidth = Math.round((Math.abs(stats.total_pnl) / maxAbsPnl) * 100)

              return (
                <div
                  key={hour}
                  className='grid grid-cols-[70px_50px_1fr_60px_70px_90px_80px] gap-2 items-center p-3 rounded bg-muted/30'
                >
                  <div className='flex items-center gap-1.5'>
                    <span className='text-sm font-mono'>{hour}</span>
                    {hour === bestHour && (
                      <Badge
                        variant='outline'
                        className='text-[10px] px-1 py-0 border-green-500/50 text-green-500'
                      >
                        Best
                      </Badge>
                    )}
                    {hour === worstHour && (
                      <Badge
                        variant='outline'
                        className='text-[10px] px-1 py-0 border-red-500/50 text-red-500'
                      >
                        Avoid
                      </Badge>
                    )}
                  </div>
                  <span className='text-center text-sm'>{stats.count}</span>
                  <span className='text-xs text-muted-foreground truncate'>
                    {stats.by_source
                      ? Object.entries(stats.by_source)
                        .sort(([, a], [, b]) => b - a)
                        .map(([src, cnt]) => `${src}: ${cnt}`)
                        .join('  ')
                      : ''}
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
                  {/* Relative P&L bar */}
                  <div className='flex items-center h-4'>
                    <div
                      className={`h-2.5 rounded-sm ${
                        stats.total_pnl >= 0 ? 'bg-green-500/40' : 'bg-red-500/40'
                      }`}
                      style={{ width: `${barWidth}%`, minWidth: barWidth > 0 ? '4px' : '0' }}
                    />
                  </div>
                </div>
              )
            })}
          </div>
          {canScrollDown && (
            <div className='absolute bottom-0 left-0 right-0 h-20 bg-gradient-to-t from-card to-transparent pointer-events-none' />
          )}
        </div>
      </CardContent>
    </Card>
  )
}
