import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'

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
  maxProfit?: number | null
  maxProfitPoints?: number | null
  maxDrawdown?: number | null
  maxDrawdownPoints?: number | null
  openCount?: number
  carriedOverCount?: number
  circuitBreaker?: CircuitBreakerDisplay | null
  days?: number
}

export function StatsGrid({
  totalTrades,
  wins,
  losses,
  totalPoints,
  totalPnl,
  winRate,
  maxProfit,
  maxProfitPoints,
  maxDrawdown,
  maxDrawdownPoints,
  openCount,
  carriedOverCount,
  circuitBreaker,
  days,
}: StatsGridProps) {
  const breakevens = totalTrades - wins - losses - (openCount ?? 0) - (carriedOverCount ?? 0)
  const showEquity = (maxProfit != null && maxProfit > 0)
    || (maxDrawdown != null && maxDrawdown < 0)

  return (
    <div
      className={`grid gap-4 ${
        circuitBreaker?.triggered
          ? (showEquity ? 'md:grid-cols-8' : 'md:grid-cols-6')
          : showEquity
          ? 'md:grid-cols-7'
          : 'md:grid-cols-5'
      }`}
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
              : totalTrades}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium'>Win / Loss / BE</CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-xl font-bold'>
            <span className='text-green-500'>{wins}</span>
            {' / '}
            <span className='text-red-500'>{losses}</span>
            {' / '}
            <span className='text-blue-500'>{breakevens}</span>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium'>Total Points</CardTitle>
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
          <CardTitle className='text-sm font-medium'>Total P&L</CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-2xl font-bold'>
            <PnLDisplay value={totalPnl} type='currency' />
          </div>
        </CardContent>
      </Card>

      {maxProfit != null && maxProfit > 0 && (
        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Peak Daily P&L</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='flex items-baseline gap-2 text-green-500'>
              <span className='text-2xl font-bold'>
                {maxProfitPoints != null
                  ? `+${maxProfitPoints.toFixed(1)}`
                  : `+${maxProfit.toFixed(0)}`}
              </span>
              {maxProfitPoints != null && (
                <span className='text-sm font-medium'>+${maxProfit.toFixed(0)}</span>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      {maxDrawdown != null && maxDrawdown < 0 && (
        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Max Daily DD</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='flex items-baseline gap-2 text-red-500'>
              <span className='text-2xl font-bold'>
                {maxDrawdownPoints != null
                  ? maxDrawdownPoints.toFixed(1)
                  : `$${maxDrawdown.toFixed(0)}`}
              </span>
              {maxDrawdownPoints != null && (
                <span className='text-sm font-medium'>${maxDrawdown.toFixed(0)}</span>
              )}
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

      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium'>Win Rate</CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-2xl font-bold'>{winRate.toFixed(0)}%</div>
        </CardContent>
      </Card>
    </div>
  )
}
