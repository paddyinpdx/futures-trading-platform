import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Info } from 'lucide-react'

interface CircuitBreakerDisplay {
  triggered: boolean
  triggeredAt?: string
  tradesClosed?: number
  pnlAtTrigger?: number
  /** Multi-day: number of days CB fired */
  dayCount?: number
}

interface StatsGridProps {
  totalTrades: number
  wins: number
  losses: number
  totalPoints: number
  totalPnl: number
  winRate: number
  profitFactor?: number | null
  maxDrawdown?: number | null
  maxDrawdownPoints?: number | null
  openCount?: number
  carriedOverCount?: number
  circuitBreaker?: CircuitBreakerDisplay | null
  days?: number
  /** Show info icon indicating values only reflect closed positions */
  backtestOpenWarning?: boolean
}

export function StatsGrid({
  totalTrades,
  wins,
  losses,
  totalPoints,
  totalPnl,
  winRate,
  profitFactor,
  maxDrawdown,
  maxDrawdownPoints,
  openCount,
  circuitBreaker,
  days,
  backtestOpenWarning,
}: StatsGridProps) {
  const showDrawdown = maxDrawdown != null && maxDrawdown < 0
  const hasDrawdownPoints = showDrawdown && maxDrawdownPoints != null

  // Base: 4 cards (Trades, W/L, Points, Trade P&L)
  // +1 for worst intraday P&L, +1 for worst intraday points (if available), +1 for circuit breaker
  let cols = 4
  if (showDrawdown) cols++
  if (hasDrawdownPoints) cols++
  if (circuitBreaker?.triggered) cols++

  const gridColsClass: Record<number, string> = {
    4: 'md:grid-cols-4',
    5: 'md:grid-cols-5',
    6: 'md:grid-cols-6',
    7: 'md:grid-cols-7',
    8: 'md:grid-cols-8',
  }

  return (
    <div
      className={`grid gap-4 ${gridColsClass[cols] ?? 'md:grid-cols-4'}`}
    >
      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium'>
            {days != null && days > 1 ? 'Trades / Days' : 'Total Trades'}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-2xl font-bold'>
            {days != null && days > 1
              ? (
                <>
                  {totalTrades} <span className='text-sm font-normal'>over</span> {days}
                </>
              )
              : openCount != null && openCount > 0
              ? (
                <>
                  {totalTrades}{' '}
                  <span className='text-sm font-normal text-muted-foreground'>
                    + {openCount} open
                  </span>
                </>
              )
              : totalTrades}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium'>Win / Loss</CardTitle>
        </CardHeader>
        <CardContent>
          <div className='flex items-baseline gap-2'>
            <span className='text-2xl font-bold'>
              <span className='text-green-500'>{wins}</span>
              {' / '}
              <span className='text-red-500'>{losses}</span>
            </span>
            <span className='text-sm font-medium'>{winRate.toFixed(0)}%</span>
            {profitFactor != null && profitFactor > 0 && (
              <span className='text-sm text-muted-foreground'>PF {profitFactor.toFixed(2)}</span>
            )}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium flex items-center gap-1'>
            Total Points
            {backtestOpenWarning && (
              <TooltipProvider delayDuration={200}>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Info className='w-3.5 h-3.5 text-yellow-500 cursor-help' />
                  </TooltipTrigger>
                  <TooltipContent side='bottom' className='bg-zinc-700 text-white border-zinc-600'>
                    <p className='text-xs'>
                      By design in Backtest mode, Total Points and Trade P&L only reflect closed
                      positions.
                    </p>
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
            )}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-2xl font-bold'>
            <span className={totalPoints >= 0 ? 'text-green-500' : 'text-red-500'}>
              {totalPoints >= 0 ? '+' : ''}
              {totalPoints.toFixed(2)}
            </span>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium flex items-center gap-1'>
            Trade P&L
            {backtestOpenWarning && (
              <TooltipProvider delayDuration={200}>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Info className='w-3.5 h-3.5 text-yellow-500 cursor-help' />
                  </TooltipTrigger>
                  <TooltipContent side='bottom' className='bg-zinc-700 text-white border-zinc-600'>
                    <p className='text-xs'>
                      By design in Backtest mode, Total Points and Trade P&L only reflect closed
                      positions.
                    </p>
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
            )}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-2xl font-bold'>
            <PnLDisplay value={totalPnl} type='currency' />
          </div>
        </CardContent>
      </Card>

      {showDrawdown && maxDrawdownPoints != null && (
        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Worst Intraday Points</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold text-red-500'>
              {maxDrawdownPoints.toFixed(1)}
            </div>
          </CardContent>
        </Card>
      )}

      {showDrawdown && (
        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Worst Intraday P&L</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold text-red-500'>
              ${maxDrawdown!.toFixed(0)}
            </div>
          </CardContent>
        </Card>
      )}

      {circuitBreaker?.triggered && (
        <Card className='border-red-500/30 bg-red-500/5'>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium text-red-400'>Circuit Breaker</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-lg font-bold text-red-400'>
              {circuitBreaker.dayCount
                ? `${circuitBreaker.dayCount} day${circuitBreaker.dayCount > 1 ? 's' : ''}`
                : circuitBreaker.triggeredAt
                ? new Date(circuitBreaker.triggeredAt).toLocaleTimeString('en-US', {
                  hour: 'numeric',
                  minute: '2-digit',
                })
                : 'Triggered'}
            </div>
            {circuitBreaker.tradesClosed != null && (
              <p className='text-xs text-muted-foreground'>
                {circuitBreaker.tradesClosed} trade{circuitBreaker.tradesClosed !== 1 ? 's' : ''}
                {' '}
                closed
                {circuitBreaker.pnlAtTrigger != null
                  && ` ($${circuitBreaker.pnlAtTrigger.toFixed(0)})`}
              </p>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  )
}
