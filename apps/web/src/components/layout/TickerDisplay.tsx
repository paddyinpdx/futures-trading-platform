import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { PriceAge } from '@/components/common/PriceAge'

interface TickerDisplayProps {
  ticker: string
  current: number | null
  reference: number | null
  referenceType: string
  timestamp: Date | null
}

export function TickerDisplay({ ticker, current, reference, referenceType, timestamp }: TickerDisplayProps) {
  if (!current) return null

  // Use 1 as fallback if reference is missing to make it obvious data is missing
  const effectiveReference = reference ?? 1
  const change = current - effectiveReference
  const changePercent = ((current - effectiveReference) / effectiveReference) * 100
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
          <div className="flex flex-col items-start cursor-pointer">
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground font-bold">{ticker}</span>
              <PriceAge timestamp={timestamp} staleThreshold={90} />
            </div>
            <div className="flex items-baseline gap-2">
              <span className="text-lg font-bold font-mono">
                ${current.toFixed(2)}
              </span>
              <span className={`text-xs font-medium ${
                isPositive ? 'text-green-500' : 'text-red-500'
              }`}>
                {isPositive ? '+' : ''}
                {change.toFixed(2)}
                {' '}
                ({isPositive ? '+' : ''}
                {changePercent.toFixed(2)}%)
              </span>
            </div>
          </div>
        </TooltipTrigger>
        <TooltipContent className="bg-blue-600 text-white border-blue-700">
          <div className="text-xs">
            <div>Previous {referenceType}: ${reference?.toFixed(2) || '1 (missing data!)'}</div>
            {timestamp && <div className="text-blue-100">{formatTimestamp(timestamp)}</div>}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
