import type { Alert } from '@/api/types'

interface AlertCardProps {
  alert: Alert
}

export function AlertCard({ alert }: AlertCardProps) {
  const time = new Date(alert.timestamp).toLocaleTimeString('en-US', {
    hour: '2-digit',
    minute: '2-digit',
  })

  return (
    <div className="flex items-center gap-2 px-3 py-2 bg-card border border-border rounded-md text-sm hover:bg-accent transition-colors">
      <span className="text-lg">{alert.icons || 'ℹ️'}</span>
      <span className="text-xs text-muted-foreground font-mono">{time}</span>
      <span className="flex-1">{alert.message}</span>
      {alert.confidence !== null && alert.confidence > 0 && (
        <span className="text-xs text-muted-foreground">
          {alert.confidence}%
        </span>
      )}
    </div>
  )
}
