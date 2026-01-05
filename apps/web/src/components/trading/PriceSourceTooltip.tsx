import { Tooltip, TooltipContent, TooltipTrigger, TooltipProvider } from '@/components/ui/tooltip'
import { Info } from 'lucide-react'
import type { QuoteSourceMetadata } from '@/types/position'

interface PriceSourceTooltipProps {
  source?: QuoteSourceMetadata
  /** Optional price value to display in tooltip */
  price?: number
  /** Label for the context (e.g., "Entry", "Exit", "Current") */
  label?: string
}

/**
 * Get display name and color for a source
 */
function getSourceDisplay(source: string): { name: string; color: string } {
  switch (source) {
    case 'schwab':
      return { name: 'Schwab', color: 'text-green-500' }
    case 'db':
      return { name: 'LocalDB', color: 'text-blue-500' }
    case 'thetadata':
      return { name: 'ThetaData', color: 'text-purple-500' }
    case 'calculated':
      return { name: 'Calculated', color: 'text-amber-500' }
    default:
      return { name: source || 'Unknown', color: 'text-muted-foreground' }
  }
}

/**
 * Get status icon for fallback chain entry (colors for blue background)
 */
function getStatusIcon(status: string): { icon: string; color: string } {
  switch (status) {
    case 'success':
      return { icon: '●', color: 'text-green-300' }
    case 'failed':
      return { icon: '✗', color: 'text-red-300' }
    case 'skipped':
      return { icon: '○', color: 'text-blue-300' }
    default:
      return { icon: '?', color: 'text-blue-300' }
  }
}

/**
 * Format timestamp for display
 */
function formatTimestamp(timestamp: string | undefined): string {
  if (!timestamp) return ''
  try {
    const date = new Date(timestamp)
    return date.toLocaleTimeString('en-US', {
      hour: 'numeric',
      minute: '2-digit',
      second: '2-digit',
      hour12: true
    })
  } catch {
    return ''
  }
}

/**
 * Get source label for Greeks
 */
function getGreeksSourceLabel(source: string | undefined): string {
  switch (source) {
    case 'live':
      return 'Live (Schwab)'
    case 'stored':
      return 'Stored (DB)'
    case 'estimated':
      return 'Estimated'
    default:
      return 'Unknown'
  }
}

/**
 * Get source label for IV
 */
function getIvSourceLabel(source: string | undefined): string {
  switch (source) {
    case 'market':
      return 'Market'
    case 'stored':
      return 'Stored'
    case 'estimated':
      return 'Estimated (ATM)'
    case 'default':
      return 'Default (15%)'
    default:
      return 'Unknown'
  }
}

/**
 * All possible sources in the waterfall order
 */
const WATERFALL_SOURCES = ['db', 'schwab', 'thetadata', 'calculated']

/**
 * Tooltip showing price source transparency.
 * Displays the waterfall of sources tried and which one provided the data.
 */
export function PriceSourceTooltip({ source, price, label }: PriceSourceTooltipProps) {
  if (!source) {
    return null
  }

  // Build the complete waterfall from fallback_chain or infer from source
  const buildWaterfall = () => {
    if (source.fallback_chain && source.fallback_chain.length > 0) {
      // Build waterfall from actual chain
      const chainMap = new Map(
        source.fallback_chain.map(item => [item.source, item])
      )

      return WATERFALL_SOURCES.map(src => {
        const chainItem = chainMap.get(src)
        if (chainItem) {
          return {
            source: src,
            status: chainItem.status,
            reason: chainItem.reason
          }
        }
        // Source not in chain - it was skipped
        return {
          source: src,
          status: 'skipped' as const,
          reason: undefined
        }
      })
    }

    // No fallback chain - just show the primary source as success
    return WATERFALL_SOURCES.map(src => ({
      source: src,
      status: src === source.price_source ? 'success' as const : 'skipped' as const,
      reason: undefined
    }))
  }

  const waterfall = buildWaterfall()
  const timestamp = formatTimestamp(source.price_source_timestamp)
  const isCalculated = source.price_source === 'calculated'

  return (
    <TooltipProvider>
      <Tooltip delayDuration={0}>
        <TooltipTrigger asChild>
          <button
            className={`ml-1 inline-flex items-center justify-center w-4 h-4 rounded-full hover:bg-muted/50 transition-colors cursor-pointer ${
              isCalculated ? 'text-amber-500' : 'text-muted-foreground/60'
            }`}
            onClick={(e) => e.stopPropagation()}
          >
            <Info className="w-3 h-3" />
          </button>
        </TooltipTrigger>
        <TooltipContent
          side="top"
          className="max-w-xs p-3 bg-blue-600 text-white border-blue-700"
        >
          <div className="space-y-2">
            {/* Header */}
            <div className="text-xs font-semibold border-b border-blue-500 pb-1">
              {label ? `${label} Price Source` : 'Price Source'}
            </div>

            {/* Waterfall visualization */}
            <div className="space-y-1">
              {waterfall.map((item) => {
                const { icon, color: statusColor } = getStatusIcon(item.status)
                const isSuccess = item.status === 'success'

                return (
                  <div
                    key={item.source}
                    className={`flex items-center gap-2 text-xs ${
                      isSuccess ? 'font-medium' : 'text-blue-200'
                    }`}
                  >
                    <span className={statusColor}>{icon}</span>
                    <span className={isSuccess ? 'text-white' : 'text-blue-200'}>
                      {item.source === 'db' ? 'LocalDB' :
                       item.source === 'schwab' ? 'Schwab' :
                       item.source === 'thetadata' ? 'ThetaData' :
                       item.source === 'calculated' ? 'Calculated' : item.source}
                    </span>
                    {isSuccess && price !== undefined && (
                      <span className="text-white">${price.toFixed(2)}</span>
                    )}
                    {isSuccess && timestamp && (
                      <span className="text-blue-200">@ {timestamp}</span>
                    )}
                    {item.status === 'failed' && item.reason && (
                      <span className="text-blue-200">({item.reason})</span>
                    )}
                  </div>
                )
              })}
            </div>

            {/* Greeks/IV source info */}
            <div className="text-xs border-t border-blue-500 pt-2 space-y-0.5">
              <div className="flex items-center gap-1">
                <span className="text-blue-200">Greeks:</span>
                <span className={source.greeks_source === 'live' ? 'text-green-300' : 'text-blue-200'}>
                  {getGreeksSourceLabel(source.greeks_source)}
                </span>
              </div>
              <div className="flex items-center gap-1">
                <span className="text-blue-200">IV:</span>
                <span className={source.iv_source === 'market' ? 'text-green-300' : 'text-blue-200'}>
                  {getIvSourceLabel(source.iv_source)}
                </span>
              </div>
            </div>

            {/* Warning for calculated source */}
            {isCalculated && (
              <div className="text-xs text-amber-300 border-t border-blue-500 pt-2 flex items-center gap-1">
                <span>⚠ Low confidence - calculated fallback</span>
              </div>
            )}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
