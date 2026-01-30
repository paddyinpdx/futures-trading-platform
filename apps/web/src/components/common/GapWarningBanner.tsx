import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { useSystemStore } from '@/stores/useSystemStore'
import { AlertTriangle } from 'lucide-react'

export function GapWarningBanner() {
  const { gaps, isMarketOpen } = useSystemStore()
  const marketOpen = isMarketOpen()

  // Check if gap is from today (ET timezone)
  const isGapFromToday = (createdAt: string) => {
    const gapDate = new Date(createdAt)
    const today = new Date()

    const gapDateET = gapDate.toLocaleDateString('en-US', { timeZone: 'America/New_York' })
    const todayET = today.toLocaleDateString('en-US', { timeZone: 'America/New_York' })

    return gapDateET === todayET
  }

  // Show gaps from today during market hours (any ticker)
  // Priority: SPX > SPY > others
  const todayGaps = gaps.filter(gap => isGapFromToday(gap.created_at))
  const activeGap = todayGaps.find(gap => gap.ticker === 'SPX')
    || todayGaps.find(gap => gap.ticker === 'SPY')
    || todayGaps[0]

  if (!activeGap || !marketOpen) return null

  const directionText = activeGap.direction === 'up' ? 'up' : 'down'
  const distanceText = activeGap.distance.toFixed(1)

  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <div className='bg-yellow-500 text-black py-2 px-4 text-center font-semibold flex items-center justify-center gap-2 cursor-pointer'>
            <AlertTriangle size={20} />
            <span>
              {activeGap.ticker} {distanceText} pts gap{' '}
              {directionText}! Fill @ ${activeGap.fill_price.toFixed(2)}
            </span>
            <AlertTriangle size={20} />
          </div>
        </TooltipTrigger>
        <TooltipContent side='bottom' className='bg-blue-600 text-white border-blue-700'>
          <div className='max-w-xs'>
            <div>
              Gap Rules: Small gaps (&lt;1%) usually fill quickly. Large gaps (&gt;1%) may not fill
              for days. If not filled by Initial Balance (first hour), becomes significant
              resistance/support.
            </div>
            <div className='mt-2'>
              {activeGap.ticker} fill price: ${activeGap.fill_price.toFixed(2)}
            </div>
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
