import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'

interface StatsGridProps {
  totalTrades: number
  wins: number
  losses: number
  totalPoints: number
  totalPnl: number
  winRate: number
  maxProfit?: number | null
  maxDrawdown?: number | null
  openCount?: number
}

export function StatsGrid({
  totalTrades,
  wins,
  losses,
  totalPoints,
  totalPnl,
  winRate,
  maxProfit,
  maxDrawdown,
  openCount,
}: StatsGridProps) {
  const breakevens = totalTrades - wins - losses - (openCount ?? 0)
  const showEquity = (maxProfit != null && maxProfit > 0)
    || (maxDrawdown != null && maxDrawdown < 0)

  return (
    <div className={`grid gap-4 ${showEquity ? 'md:grid-cols-7' : 'md:grid-cols-5'}`}>
      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium'>Total Trades</CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-2xl font-bold'>{totalTrades}</div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
          <CardTitle className='text-sm font-medium'>Win / Loss / BE</CardTitle>
        </CardHeader>
        <CardContent>
          <div className='text-2xl font-bold'>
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
            <CardTitle className='text-sm font-medium'>Peak P&L</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold text-green-500'>
              +${maxProfit.toFixed(0)}
            </div>
          </CardContent>
        </Card>
      )}

      {maxDrawdown != null && maxDrawdown < 0 && (
        <Card>
          <CardHeader className='flex flex-row items-center justify-between space-y-0 pb-2'>
            <CardTitle className='text-sm font-medium'>Max Drawdown</CardTitle>
          </CardHeader>
          <CardContent>
            <div className='text-2xl font-bold text-red-500'>
              ${maxDrawdown.toFixed(0)}
            </div>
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
