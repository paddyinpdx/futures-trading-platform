import { Card, CardContent } from '@/components/ui/card'
import type { DisqualBreakdown } from '@/types/backtest'
import { ALERT_TYPE_MAP, getAlertTypeColor } from '@/utils/alertTypes'
import { formatExitReason, getExitReasonColor } from '@/utils/exitReasons'

/** Pivot by_source_and_reason (source→reason→count) into reason→{total, bySrc} aggregated by category. */
function pivotByReason(
  bySAR: Record<string, Record<string, number>>,
): { label: string; total: number; bySrc: Record<string, number> }[] {
  const map: Record<string, { total: number; bySrc: Record<string, number> }> = {}
  for (const [source, reasons] of Object.entries(bySAR)) {
    for (const [reason, count] of Object.entries(reasons)) {
      const category = reason.split(':')[0].trim()
      const label = category
        .replace(/_/g, ' ')
        .replace(/\b\w/g, c => c.toUpperCase())
        .replace(/Max Trades (\d+) Reached/, 'Max Trades of $1 Reached')
        .replace(/\bRth\b/g, 'RTH')
      if (!map[label]) map[label] = { total: 0, bySrc: {} }
      map[label].total += count
      map[label].bySrc[source] = (map[label].bySrc[source] ?? 0) + count
    }
  }
  return Object.entries(map)
    .sort(([, a], [, b]) => b.total - a.total)
    .map(([label, data]) => ({ label, ...data }))
}

interface TradeBreakdownCardProps {
  alertTypeCounts?: Record<string, number>
  exitBreakdown?: Record<string, number>
  disqualBreakdown?: DisqualBreakdown
  ticker?: string
}

export function TradeBreakdownCard(
  { alertTypeCounts, exitBreakdown, disqualBreakdown, ticker }: TradeBreakdownCardProps,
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
            <span className='font-semibold'>{ticker ? `${ticker} Trades` : 'Trades'}</span>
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
          <details className='text-muted-foreground marker:text-muted-foreground'>
            <summary className='cursor-pointer'>
              <span className='inline-flex flex-wrap items-center gap-x-6 gap-y-2'>
                <span className='font-semibold'>
                  Disqualified Alerts
                  <span className='ml-2 text-xs font-normal'>
                    ({disqualBreakdown.total_disqualified})
                  </span>
                </span>
                {Object.entries(disqualBreakdown.by_source)
                  .sort(([, a], [, b]) => b - a)
                  .map(([source, count]) => (
                    <span key={source}>
                      {source}: {count}
                    </span>
                  ))}
              </span>
            </summary>
            <table className='mt-2 ml-5 text-sm'>
              <tbody>
                {pivotByReason(disqualBreakdown.by_source_and_reason).map((
                  { label, total, bySrc },
                ) => (
                  <tr key={label}>
                    <td className='pr-4 whitespace-nowrap align-baseline'>
                      {label}
                      <span className='ml-1 text-xs'>({total})</span>
                    </td>
                    <td className='text-xs align-baseline'>
                      <span className='flex flex-wrap gap-x-4'>
                        {Object.entries(bySrc)
                          .sort(([, a], [, b]) => b - a)
                          .map(([source, count]) => <span key={source}>{source}: {count}</span>)}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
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
