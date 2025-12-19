import { Card, CardContent } from '@/components/ui/card'
import { DirectionBadge } from '@/components/trading/DirectionBadge'
import type { Alert } from '@/api/types'
import { cn } from '@/lib/utils'

interface AlertCardProps {
  alert: Alert
}

export function AlertCard({ alert }: AlertCardProps) {
  const isSignal = alert.alert_type === 'signal'
  const time = new Date(alert.timestamp).toLocaleTimeString('en-US', {
    hour: '2-digit',
    minute: '2-digit',
  })

  return (
    <Card className={cn(
      "transition-colors",
      isSignal && "border-l-4",
      isSignal && alert.direction === 'bullish' && "border-l-success",
      isSignal && alert.direction === 'bearish' && "border-l-destructive"
    )}>
      <CardContent className="p-4">
        <div className="flex items-start justify-between gap-4">
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 mb-1">
              <span className="text-xs text-muted-foreground">{time}</span>
              <span className="text-xs font-mono text-muted-foreground">{alert.source}</span>
              {alert.direction && <DirectionBadge direction={alert.direction} />}
            </div>

            <p className="text-sm mb-2 break-words">{alert.message}</p>

            <div className="flex flex-wrap gap-2 text-xs">
              {alert.ticker && (
                <span className="px-2 py-0.5 rounded bg-secondary text-secondary-foreground">
                  {alert.ticker}
                </span>
              )}
              {alert.confidence !== null && (
                <span className={cn(
                  "px-2 py-0.5 rounded font-medium",
                  alert.confidence >= 75 ? "bg-success/20 text-success" :
                  alert.confidence >= 50 ? "bg-yellow-500/20 text-yellow-500" :
                  "bg-destructive/20 text-destructive"
                )}>
                  {alert.confidence}% conf
                </span>
              )}
              {alert.price !== null && (
                <span className="px-2 py-0.5 rounded bg-muted text-muted-foreground">
                  ${alert.price.toFixed(2)}
                </span>
              )}
            </div>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}
