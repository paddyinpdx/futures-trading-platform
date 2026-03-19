import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { useSystemStore } from '@/stores/useSystemStore'
import { Zap } from 'lucide-react'

export function OnCompressionBanner() {
  const { marketStatus, activeProfileTicker } = useSystemStore()

  const compression = marketStatus?.on_compression
  if (!compression || compression.classification !== 'tight') return null
  // Only show if the ON data matches the active profile ticker
  if (activeProfileTicker && compression.ticker !== activeProfileTicker) return null

  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <div className='bg-green-500 text-white py-2 px-4 text-center font-semibold flex items-center justify-center gap-2 cursor-pointer'>
            <Zap size={20} />
            <span>
              {compression.ticker} overnight range is tight ({compression.depth.toFixed(0)}{' '}
              pts). Watch for breakout at the open.
            </span>
            <Zap size={20} />
          </div>
        </TooltipTrigger>
        <TooltipContent side='bottom' className='bg-green-700 text-white border-green-800'>
          <div className='max-w-xs'>
            <div>
              Tight ON sessions historically produce large directional moves at RTH open. Consider
              manual entry with larger size on confirmed breakout of the ON range.
            </div>
            <div className='mt-2'>
              ON Range: {compression.low.toFixed(2)} - {compression.high.toFixed(2)}{' '}
              ({compression.depth.toFixed(0)} pts)
            </div>
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
