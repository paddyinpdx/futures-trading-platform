interface TickerDisplayProps {
  ticker: string
  current: number | null
  reference: number | null
  referenceType: string
}

export function TickerDisplay({ ticker, current, reference, referenceType }: TickerDisplayProps) {
  if (!current) return null

  const change = reference ? current - reference : 0
  const changePercent = reference ? ((current - reference) / reference) * 100 : 0
  const isPositive = change >= 0

  return (
    <div className="flex flex-col items-start">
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
  )
}
