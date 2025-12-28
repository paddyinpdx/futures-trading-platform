import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'

interface TickerDisplayProps {
  ticker: string
  current: number | null
  reference: number | null
  referenceType: string
  timestamp: Date | null
}

export function TickerDisplay({ ticker, current, reference, referenceType, timestamp }: TickerDisplayProps) {
  if (!current) return null

  const change = reference ? current - reference : 0
  const changePercent = reference ? ((current - reference) / reference) * 100 : 0
  const isPositive = change >= 0

  const formatTimestamp = (date: Date) => {
    return new Date(date).toLocaleString('en-US', {
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
      hour12: true
    })
  }

  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <div className="flex flex-col items-start cursor-help">
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground font-bold">{ticker}</span>
            </div>
            <div className="flex items-baseline gap-2">
              <span className="text-lg font-bold font-mono">
                ${current.toFixed(2)}
              </span>
              {reference && (
                <span className={`text-sm font-medium ${
                  isPositive ? 'text-green-500' : 'text-red-500'
                }`}>
                  {isPositive ? '+' : ''}
                  {change.toFixed(2)}
                  {' '}
                  ({isPositive ? '+' : ''}
                  {changePercent.toFixed(2)}%)
                </span>
              )}
            </div>
          </div>
        </TooltipTrigger>
        <TooltipContent>
          <div className="text-xs">
            <div>Previous {referenceType}: ${reference?.toFixed(2) || 'N/A'}</div>
            {timestamp && <div className="text-muted-foreground">{formatTimestamp(timestamp)}</div>}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
