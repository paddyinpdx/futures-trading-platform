import { useState, useEffect } from 'react'
import { AlertTriangle } from 'lucide-react'
import { useSystemStore } from '@/stores/useSystemStore'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'

// Check if market is open (9:30 AM - 4:00 PM ET)
function isMarketOpen(): boolean {
  const now = new Date()

  // Get ET time components using formatToParts
  const formatter = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    hour: 'numeric',
    minute: 'numeric',
    weekday: 'short',
    hour12: false
  })

  const parts = formatter.formatToParts(now)
  const weekday = parts.find(p => p.type === 'weekday')?.value
  const hour = parseInt(parts.find(p => p.type === 'hour')?.value || '0')
  const minute = parseInt(parts.find(p => p.type === 'minute')?.value || '0')

  // Weekend check
  if (weekday === 'Sat' || weekday === 'Sun') return false

  // Market hours: 9:30 AM - 4:00 PM ET
  const currentMinutes = hour * 60 + minute
  const marketOpen = 9 * 60 + 30  // 9:30 AM
  const marketClose = 16 * 60      // 4:00 PM

  return currentMinutes >= marketOpen && currentMinutes < marketClose
}

export function GapWarningBanner() {
  const { gaps } = useSystemStore()
  const [marketOpen, setMarketOpen] = useState(isMarketOpen())

  // Update market status every minute
  useEffect(() => {
    const interval = setInterval(() => {
      setMarketOpen(isMarketOpen())
    }, 60000) // Check every minute

    return () => clearInterval(interval)
  }, [])

  // Only show for SPX gaps that are from today and only during market hours
  const spxGap = gaps.find(gap => gap.ticker === 'SPX')

  // Check if gap is from today (ET timezone)
  const isGapFromToday = (createdAt: string) => {
    const gapDate = new Date(createdAt)
    const today = new Date()

    const gapDateET = gapDate.toLocaleDateString('en-US', { timeZone: 'America/New_York' })
    const todayET = today.toLocaleDateString('en-US', { timeZone: 'America/New_York' })

    return gapDateET === todayET
  }

  if (!spxGap || !marketOpen || !isGapFromToday(spxGap.created_at)) return null

  const directionText = spxGap.direction === 'up' ? 'up' : 'down'
  const distanceText = spxGap.distance.toFixed(1)

  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <div className="bg-yellow-500 text-black py-2 px-4 text-center font-semibold flex items-center justify-center gap-2 cursor-pointer">
            <AlertTriangle size={20} />
            <span>
              {distanceText} points gap {directionText} today! Gap Rules apply.
            </span>
            <AlertTriangle size={20} />
          </div>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="bg-blue-600 text-white border-blue-700">
          <div className="max-w-xs">
            <div>Gap Rules: Small gaps (&lt;1%) usually fill quickly. Large gaps (&gt;1%) may not fill for days. If not filled by Initial Balance (first hour), becomes significant resistance/support.</div>
            <div className="mt-2">Fill price: ${spxGap.fill_price.toFixed(2)}</div>
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
