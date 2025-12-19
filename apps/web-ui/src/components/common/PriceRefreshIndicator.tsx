import { useEffect, useState } from 'react'

interface PriceRefreshIndicatorProps {
  refreshInterval?: number // in seconds
}

export function PriceRefreshIndicator({ refreshInterval = 30 }: PriceRefreshIndicatorProps) {
  const [progress, setProgress] = useState(0)

  useEffect(() => {
    const updateProgress = () => {
      const now = new Date()
      const seconds = now.getSeconds()
      const milliseconds = now.getMilliseconds()

      // Calculate position within the current interval
      const totalMs = (seconds * 1000) + milliseconds
      const cycleMs = refreshInterval * 1000
      const positionInCycle = totalMs % cycleMs
      const percentage = (positionInCycle / cycleMs) * 100

      setProgress(percentage)
    }

    // Update immediately
    updateProgress()

    // Update every 100ms for smooth animation
    const interval = setInterval(updateProgress, 100)

    return () => clearInterval(interval)
  }, [refreshInterval])

  // Circular progress ring
  const radius = 6
  const circumference = 2 * Math.PI * radius
  const strokeDashoffset = circumference - (progress / 100) * circumference

  return (
    <svg width="16" height="16" className="inline-block ml-1.5">
      {/* Background circle */}
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        className="text-muted-foreground opacity-20"
      />
      {/* Progress circle */}
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeDasharray={circumference}
        strokeDashoffset={strokeDashoffset}
        strokeLinecap="round"
        className="text-primary transition-all duration-100"
        style={{
          transform: 'rotate(-90deg)',
          transformOrigin: '50% 50%',
        }}
      />
    </svg>
  )
}
