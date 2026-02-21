import { Card, CardContent } from '@/components/ui/card'
import type { DisqualBreakdown } from '@/types/backtest'
import { ALERT_TYPE_MAP, getAlertTypeColor } from '@/utils/alertTypes'
import { formatExitReason, getExitReasonColor } from '@/utils/exitReasons'

/** Aggregate skip reasons by the category prefix (part before first ":") and title-case. */
function aggregateReasons(byReason: Record<string, number>): Record<string, number> {
  const grouped: Record<string, number> = {}
  for (const [reason, count] of Object.entries(byReason)) {
    const category = reason.split(':')[0].trim()
    const label = category.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
    grouped[label] = (grouped[label] ?? 0) + count
  }
  return grouped
}

interface TradeBreakdownCardProps {
  alertTypeCounts?: Record<string, number>
  exitBreakdown?: Record<string, number>
  disqualBreakdown?: DisqualBreakdown
}

export function TradeBreakdownCard(
  { alertTypeCounts, exitBreakdown, disqualBreakdown }: TradeBreakdownCardProps,
) {
  const hasAlertTypes = alertTypeCounts && Object.keys(alertTypeCounts).length > 0
  const hasExitBreakdown = exitBreakdown && Object.keys(exitBreakdown).length > 0
  const hasDisqual = disqualBreakdown && disqualBreakdown.total_disqualified > 0

  if (!hasAlertTypes && !hasExitBreakdown && !hasDisqual) return null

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
        {hasDisqual && (
          <div className='space-y-2'>
            <div className='flex flex-wrap items-center gap-x-6 gap-y-2'>
              <span className='font-semibold text-muted-foreground'>
                Disqualified Alerts
                <span className='ml-2 text-xs font-normal'>
                  ({disqualBreakdown.total_disqualified})
                </span>
              </span>
              {Object.entries(disqualBreakdown.by_source)
                .sort(([, a], [, b]) => b - a)
                .map(([source, count]) => (
                  <span key={source} className='text-muted-foreground'>
                    {source}: {count}
                  </span>
                ))}
            </div>
            <div className='flex flex-wrap items-center gap-x-4 gap-y-1 pl-4'>
              {Object.entries(aggregateReasons(disqualBreakdown.by_reason))
                .sort(([, a], [, b]) => b - a)
                .map(([label, count]) => (
                  <span key={label} className='text-xs text-muted-foreground'>
                    {label}: {count}
                  </span>
                ))}
            </div>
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
