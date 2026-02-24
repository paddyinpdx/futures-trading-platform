import { PriceAge } from '@/components/common/PriceAge'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'

interface TickerDisplayProps {
  ticker: string
  current: number | null
  reference: number | null
  referenceType: string
  timestamp: Date | null
}

export function TickerDisplay(
  { ticker, current, reference, referenceType, timestamp }: TickerDisplayProps,
) {
  if (!current) return null

  const hasReference = reference != null && reference > 0
  const change = hasReference ? current - reference : null
  const changePercent = hasReference ? ((current - reference) / reference) * 100 : null
  const isPositive = change != null && change >= 0

  const formatTimestamp = (date: Date) => {
    return new Date(date).toLocaleString('en-US', {
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
      hour12: true,
    })
  }

  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <div className='flex flex-col items-start cursor-pointer'>
            <div className='flex items-center gap-2'>
              <span className='text-xs text-muted-foreground font-bold'>{ticker}</span>
              <PriceAge timestamp={timestamp} staleThreshold={90} />
            </div>
            <div className='flex items-baseline gap-2'>
              <span className='text-lg font-bold font-mono'>
                ${current.toFixed(2)}
              </span>
              {change != null && changePercent != null
                ? (
                  <span
                    className={`text-xs font-medium ${
                      isPositive ? 'text-green-500' : 'text-red-500'
                    }`}
                  >
                    {isPositive ? '+' : ''}
                    {change.toFixed(2)} ({isPositive ? '+' : ''}
                    {changePercent.toFixed(2)}%)
                  </span>
                )
                : <span className='text-xs text-muted-foreground'>—</span>}
            </div>
          </div>
        </TooltipTrigger>
        <TooltipContent className='bg-blue-600 text-white border-blue-700'>
          <div className='text-xs'>
            <div>
              {referenceType === 'settlement' ? 'Settlement' : `Previous ${referenceType}`}:{' '}
              {hasReference ? `$${reference.toFixed(2)}` : 'N/A'}
            </div>
            {timestamp && <div className='text-blue-100'>{formatTimestamp(timestamp)}</div>}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
