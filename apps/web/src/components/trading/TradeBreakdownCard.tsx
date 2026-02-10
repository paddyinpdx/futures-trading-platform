import { Card, CardContent } from '@/components/ui/card'
import { ALERT_TYPE_MAP, getAlertTypeColor } from '@/utils/alertTypes'
import { formatExitReason, getExitReasonColor } from '@/utils/exitReasons'

interface TradeBreakdownCardProps {
  alertTypeCounts?: Record<string, number>
  exitBreakdown?: Record<string, number>
}

export function TradeBreakdownCard({ alertTypeCounts, exitBreakdown }: TradeBreakdownCardProps) {
  const hasAlertTypes = alertTypeCounts && Object.keys(alertTypeCounts).length > 0
  const hasExitBreakdown = exitBreakdown && Object.keys(exitBreakdown).length > 0

  if (!hasAlertTypes && !hasExitBreakdown) return null

  return (
    <Card>
      <CardContent className='py-4 space-y-3'>
        {hasAlertTypes && (
          <div className='flex flex-wrap items-center gap-x-6 gap-y-2'>
            <span className='font-semibold'>Trade Alert Types</span>
            {Object.entries(alertTypeCounts)
              .sort(([, a], [, b]) => b - a)
              .map(([source, count]) => {
                const info = ALERT_TYPE_MAP[source.toUpperCase()]
                const icon = info?.icon ?? '📢'
                return (
                  <span key={source} className={getAlertTypeColor(source)}>
                    {icon} {source}: {count}
                  </span>
                )
              })}
          </div>
        )}
        {hasExitBreakdown && (
          <div className='flex flex-wrap items-center gap-x-6 gap-y-2'>
            <span className='font-semibold'>Exit Breakdown</span>
            {Object.entries(exitBreakdown)
              .sort(([, a], [, b]) => b - a)
              .map(([reason, count]) => (
                <span key={reason} className={getExitReasonColor(reason)}>
                  {formatExitReason(reason)}: {count}
                </span>
              ))}
          </div>
        )}
      </CardContent>
    </Card>
  )
}
