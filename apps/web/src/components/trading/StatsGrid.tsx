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
  ibkrPnl?: number | null
  ibkrPoints?: number | null
  unlinkedFillCount?: number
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
  circuitBreaker,
  days,
  ibkrPnl,
  ibkrPoints,
  unlinkedFillCount,
}: StatsGridProps) {
  const showEquity = (maxProfit != null && maxProfit > 0)
    || (maxDrawdown != null && maxDrawdown < 0)
  const showIbkr = ibkrPnl != null

  // Base: 4 cards (Trades, W/L, Points, Trade P&L)
  // +1 for IBKR P&L, +2 for equity (peak + drawdown), +1 for circuit breaker
  let cols = 4
  if (showIbkr) cols++
  if (showEquity) cols += 2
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
          <CardTitle className='text-sm font-medium'>Trade P&L</CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-2xl font-bold'>
            <PnLDisplay value={totalPnl} type='currency' />
          </div>
        </CardContent>
      </Card>

      {showIbkr && (
        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>
              IBKR P&L
              {unlinkedFillCount != null && unlinkedFillCount > 0 && (
                <span
                  className='ml-2 text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400 border border-amber-500/20'
                  title={`${unlinkedFillCount} fill${
                    unlinkedFillCount !== 1 ? 's' : ''
                  } not linked to a Keryx trade`}
                >
                  {unlinkedFillCount} unlinked
                </span>
              )}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold'>
              <PnLDisplay value={ibkrPnl!} type='currency' />
            </div>
            {ibkrPoints != null && (
              <p className='text-xs text-muted-foreground'>
                {ibkrPoints >= 0 ? '+' : ''}
                {ibkrPoints.toFixed(2)} pts
              </p>
            )}
          </CardContent>
        </Card>
      )}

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
            <CardTitle className='text-sm font-medium'>Max Daily Drawdown</CardTitle>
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
    </div>
  )
}
