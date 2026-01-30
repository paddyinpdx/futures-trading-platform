import { cn } from '@/lib/utils'

interface DirectionBadgeProps {
  direction: 'long' | 'short'
  className?: string
}

export function DirectionBadge({ direction, className }: DirectionBadgeProps) {
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium',
        direction === 'long'
          ? 'bg-success/20 text-success'
          : 'bg-destructive/20 text-destructive',
        className,
      )}
    >
      {direction === 'long' ? '🐂 Bull' : '🐻 Bear'}
    </span>
  )
}
