import { useSystemStore } from '@/stores/useSystemStore'
import { AlertTriangle } from 'lucide-react'
import { useEffect, useState } from 'react'

interface PriceAgeProps {
  /** ISO timestamp string or Date object */
  timestamp: string | Date | null | undefined
  /** Seconds after which to show warning styling (default: 90) */
  staleThreshold?: number
  /** Additional CSS classes */
  className?: string
  /** Show the warning icon when stale */
  showIcon?: boolean
}

function formatAge(seconds: number): string {
  if (seconds < 60) return `${seconds}s ago`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  const mins = minutes % 60
  return `${hours}h ${mins}m ago`
}

export function PriceAge({
  timestamp,
  staleThreshold = 90,
  className = '',
  showIcon = true,
}: PriceAgeProps) {
  const [age, setAge] = useState(0)

  useEffect(() => {
    if (!timestamp) return

    const updateAge = () => {
      const ts = typeof timestamp === 'string' ? new Date(timestamp) : timestamp
      const elapsed = Math.floor((Date.now() - ts.getTime()) / 1000)
      setAge(elapsed)
    }

    updateAge()
    const interval = setInterval(updateAge, 1000)

    return () => clearInterval(interval)
  }, [timestamp])

  const marketOpen = useSystemStore((s) => s.marketStatus?.is_open ?? false)

  if (!timestamp) return null
  if (age < 60 || !marketOpen) return null

  const isStale = age >= staleThreshold

  return (
    <span
      className={`text-xs flex items-center gap-1 ${
        isStale ? 'text-red-500 font-medium' : 'text-muted-foreground/60'
      } ${className}`}
    >
      {showIcon && isStale && <AlertTriangle className='w-3 h-3' />}
      {formatAge(age)}
    </span>
  )
}
