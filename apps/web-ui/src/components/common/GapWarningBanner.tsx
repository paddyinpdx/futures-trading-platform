import { AlertTriangle } from 'lucide-react'
import { useSystemStore } from '@/stores/useSystemStore'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'

export function GapWarningBanner() {
  const { gaps } = useSystemStore()

  // Only show for SPX gaps
  const spxGap = gaps.find(gap => gap.ticker === 'SPX')

  if (!spxGap) return null

  const directionText = spxGap.direction === 'up' ? 'up' : 'down'
  const distanceText = spxGap.distance.toFixed(1)

  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <div className="bg-yellow-500 text-black py-2 px-4 text-center font-semibold flex items-center justify-center gap-2 cursor-help">
            <AlertTriangle size={20} />
            <span>
              {distanceText} points gap {directionText} today! Gap Rules apply.
            </span>
            <AlertTriangle size={20} />
          </div>
        </TooltipTrigger>
        <TooltipContent side="bottom">
          <div className="max-w-xs">
            <div>Gap Rules: Small gaps (&lt;1%) usually fill quickly. Large gaps (&gt;1%) may not fill for days. If not filled by Initial Balance (first hour), becomes significant resistance/support. Fill price: ${spxGap.fill_price.toFixed(2)}</div>
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
