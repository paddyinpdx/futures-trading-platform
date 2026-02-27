import { formatCurrency, formatPercent } from '@/lib/utils'
import { cn } from '@/lib/utils'

interface PnLDisplayProps {
  value: number
  type: 'percent' | 'currency'
  className?: string
}

export function PnLDisplay({ value, type, className }: PnLDisplayProps) {
  const isPositive = value >= 0
  const formatted = type === 'percent' ? formatPercent(value) : formatCurrency(value)

  return (
    <span
      className={cn(
        'font-bold',
        isPositive ? 'text-green-500' : 'text-red-500',
        className,
      )}
    >
      {formatted}
    </span>
  )
}
