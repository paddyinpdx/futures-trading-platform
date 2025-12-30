import type { Alert } from '@/api/types'
import { cn } from '@/lib/utils'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Info } from 'lucide-react'

interface AlertCardProps {
  alert: Alert
}

interface AlertStyle {
  badge?: { icon: string; label: string; color: string }
  borderColor: string
  bgColor: string
}

export function AlertCard({ alert }: AlertCardProps) {
  const date = new Date(alert.timestamp)
  const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
  const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })

  const isBullish = alert.direction === 'bullish'
  const isBearish = alert.direction === 'bearish'
  const msg = alert.message.toLowerCase()

  // Parse qualification_details if it's a JSON string
  const qualificationDetails = alert.qualification_details
    ? typeof alert.qualification_details === 'string'
      ? JSON.parse(alert.qualification_details)
      : alert.qualification_details
    : null

  // Determine alert style based on message content
  const getAlertStyle = (): AlertStyle => {
    // Golden Cross
    if (msg.includes('golden cross')) {
      return {
        badge: { icon: '✨', label: 'Golden Cross', color: 'bg-yellow-500/20 text-yellow-600 dark:text-yellow-400 border-yellow-500/30' },
        borderColor: 'border-l-yellow-500',
        bgColor: 'bg-yellow-500/5'
      }
    }

    // Death Cross
    if (msg.includes('death cross')) {
      return {
        badge: { icon: '💀', label: 'Death Cross', color: 'bg-gray-500/20 text-gray-700 dark:text-gray-300 border-gray-500/30' },
        borderColor: 'border-l-gray-500',
        bgColor: 'bg-gray-500/5'
      }
    }

    // VWAP proximity
    if (msg.includes('vwap')) {
      return {
        badge: { icon: '〰️', label: 'Near VWAP', color: 'bg-cyan-500/20 text-cyan-700 dark:text-cyan-400 border-cyan-500/30' },
        borderColor: 'border-l-cyan-500',
        bgColor: 'bg-cyan-500/5'
      }
    }

    // SMA/EMA proximity
    if (msg.includes('sma') || msg.includes('ema')) {
      return {
        badge: { icon: '📊', label: 'Near MA', color: 'bg-purple-500/20 text-purple-700 dark:text-purple-400 border-purple-500/30' },
        borderColor: 'border-l-purple-500',
        bgColor: 'bg-purple-500/5'
      }
    }

    // Level approaches
    if (msg.includes('approach')) {
      return {
        badge: { icon: '📍', label: 'Approaching', color: 'bg-orange-500/20 text-orange-700 dark:text-orange-400 border-orange-500/30' },
        borderColor: 'border-l-orange-500',
        bgColor: 'bg-orange-500/5'
      }
    }

    // Breaks
    if (msg.includes('broke')) {
      return {
        badge: { icon: '💥', label: 'Breakout', color: 'bg-pink-500/20 text-pink-700 dark:text-pink-400 border-pink-500/30' },
        borderColor: 'border-l-pink-500',
        bgColor: 'bg-pink-500/5'
      }
    }

    // Bounces
    if (msg.includes('bounce')) {
      return {
        badge: { icon: '↩️', label: 'Bounce', color: 'bg-teal-500/20 text-teal-700 dark:text-teal-400 border-teal-500/30' },
        borderColor: 'border-l-teal-500',
        bgColor: 'bg-teal-500/5'
      }
    }

    // Reclaim
    if (msg.includes('reclaim')) {
      return {
        badge: { icon: '🔄', label: 'Reclaimed', color: 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-400 border-emerald-500/30' },
        borderColor: 'border-l-emerald-500',
        bgColor: 'bg-emerald-500/5'
      }
    }

    // Momentum
    if (msg.includes('momentum')) {
      const momentumIcon = isBullish ? '🚀' : '⬇️'
      const momentumLabel = isBullish ? 'Bull Momentum' : 'Bear Momentum'
      return {
        badge: { icon: momentumIcon, label: momentumLabel, color: isBullish ? 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30' : 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30' },
        borderColor: isBullish ? 'border-l-green-500' : 'border-l-red-500',
        bgColor: isBullish ? 'bg-green-500/5' : 'bg-red-500/5'
      }
    }

    // Bullish/Bearish signals
    if (isBullish) {
      return {
        badge: { icon: '🐂', label: 'Bullish', color: 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30' },
        borderColor: 'border-l-green-500',
        bgColor: 'bg-green-500/5'
      }
    }

    if (isBearish) {
      return {
        badge: { icon: '🐻', label: 'Bearish', color: 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30' },
        borderColor: 'border-l-red-500',
        bgColor: 'bg-red-500/5'
      }
    }

    // Default for other alerts
    return {
      badge: { icon: '📢', label: 'Signal', color: 'bg-blue-500/20 text-blue-700 dark:text-blue-400 border-blue-500/30' },
      borderColor: 'border-l-blue-500',
      bgColor: 'bg-blue-500/5'
    }
  }

  const style = getAlertStyle()

  return (
    <div
      className={cn(
        "flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all",
        style.borderColor,
        style.bgColor
      )}
    >
      {/* DateTime */}
      <span className="text-xs text-muted-foreground font-mono whitespace-nowrap">
        {dateStr} {timeStr}
      </span>

      {/* Ticker Badge */}
      <span className="px-2 py-0.5 rounded-md bg-slate-500/20 text-slate-700 dark:text-slate-300 border border-slate-500/30 text-xs font-bold whitespace-nowrap">
        {alert.ticker}
      </span>

      {/* Alert Type Badge */}
      {style.badge && (
        <span className={cn(
          "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
          style.badge.color
        )}>
          {style.badge.icon} {style.badge.label}
        </span>
      )}

      {/* Message */}
      <span className="flex-1 min-w-0 font-medium">{alert.message}</span>

      {/* Confidence Badge with Qualification Details */}
      {(alert.raw_score !== null && alert.raw_score !== undefined && alert.raw_score > 0) && (
        <TooltipProvider>
          <div className="flex items-center gap-1.5">
            {/* Raw Confidence */}
            <span
              className={cn(
                "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                (alert.raw_score ?? 0) >= 75 && "bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30",
                (alert.raw_score ?? 0) >= 50 && (alert.raw_score ?? 0) < 75 && "bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 border-yellow-500/30",
                (alert.raw_score ?? 0) < 50 && "bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30"
              )}
            >
              {alert.raw_score}%
            </span>

            {/* Arrow */}
            <span
              className={cn(
                "text-xs font-bold",
                (alert.qualified_score ?? 0) > (alert.raw_score ?? 0) && "text-green-500",
                (alert.qualified_score ?? 0) < (alert.raw_score ?? 0) && "text-red-500",
                (alert.qualified_score ?? 0) === (alert.raw_score ?? 0) && "text-gray-500"
              )}
            >
              →
            </span>

            {/* Qualified Confidence */}
            <span
              className={cn(
                "px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border",
                (alert.qualified_score ?? 0) >= 75 && "bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30",
                (alert.qualified_score ?? 0) >= 50 && (alert.qualified_score ?? 0) < 75 && "bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 border-yellow-500/30",
                (alert.qualified_score ?? 0) < 50 && "bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30"
              )}
            >
              {alert.qualified_score ?? 0}%
            </span>

            {/* Info Icon with Tooltip */}
            {qualificationDetails && (
              <Tooltip delayDuration={0}>
                <TooltipTrigger asChild>
                  <span className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-blue-500/20 text-blue-600 cursor-pointer">
                    <Info className="w-3 h-3" />
                  </span>
                </TooltipTrigger>
                <TooltipContent
                  className="w-80 bg-blue-500 text-white border-blue-600 p-0 max-h-none"
                  sideOffset={5}
                  collisionPadding={0}
                  avoidCollisions={false}
                >
                  <div className="p-3 space-y-2">
                    {/* Confidence Score Change */}
                    <div className="text-xs border-b border-white/20 pb-1.5">
                      <span className="font-semibold">Raw: {alert.raw_score}% → Qualified: {alert.qualified_score}%</span>
                    </div>

                    {/* Tags */}
                    {qualificationDetails?.tags && Array.isArray(qualificationDetails.tags) && qualificationDetails.tags.length > 0 && (
                      <div>
                        <p className="font-semibold text-xs mb-1">Tags:</p>
                        <div className="flex flex-wrap gap-1">
                          {qualificationDetails.tags.map((tag: string, idx: number) => (
                            <span key={idx} className="px-1.5 py-0.5 bg-white/20 rounded text-xs">
                              {tag}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Support/Resistance */}
                    {(qualificationDetails?.nearest_support || qualificationDetails?.nearest_resistance) && (
                      <div>
                        {qualificationDetails.nearest_support && (
                          <div className="text-xs">
                            <span className="font-semibold">Support: </span>
                            {typeof qualificationDetails.nearest_support === 'object' ? (
                              <span>
                                {qualificationDetails.nearest_support.price?.toFixed(2)}
                                <span className="text-white/70 ml-1">
                                  ({qualificationDetails.nearest_support.name}, {qualificationDetails.nearest_support.distance?.toFixed(1)} pts {qualificationDetails.nearest_support.side})
                                </span>
                              </span>
                            ) : (
                              <span>{qualificationDetails.nearest_support}</span>
                            )}
                          </div>
                        )}
                        {qualificationDetails.nearest_resistance && (
                          <div className="text-xs">
                            <span className="font-semibold">Resistance: </span>
                            {typeof qualificationDetails.nearest_resistance === 'object' ? (
                              <span>
                                {qualificationDetails.nearest_resistance.price?.toFixed(2)}
                                <span className="text-white/70 ml-1">
                                  ({qualificationDetails.nearest_resistance.name}, {qualificationDetails.nearest_resistance.distance?.toFixed(1)} pts {qualificationDetails.nearest_resistance.side})
                                </span>
                              </span>
                            ) : (
                              <span>{qualificationDetails.nearest_resistance}</span>
                            )}
                          </div>
                        )}
                      </div>
                    )}

                    {/* Confluence - only show if > 0 */}
                    {qualificationDetails?.confluence_count !== undefined && qualificationDetails.confluence_count > 0 && (
                      <div className="text-xs">
                        <span className="font-semibold">Confluence: </span>
                        <span>{qualificationDetails.confluence_count}</span>
                      </div>
                    )}

                    {/* Directional Bias */}
                    {qualificationDetails?.directional_bias && (
                      <div className="text-xs">
                        <span className="font-semibold">Bias: </span>
                        <span className="capitalize">{qualificationDetails.directional_bias}</span>
                      </div>
                    )}

                    {/* Skip Reason */}
                    {qualificationDetails?.skip_reason && (
                      <div className="text-xs text-red-200">
                        <span className="font-semibold">Skip Reason: </span>
                        <span>{qualificationDetails.skip_reason}</span>
                      </div>
                    )}
                  </div>
                </TooltipContent>
              </Tooltip>
            )}
          </div>
        </TooltipProvider>
      )}

      {/* Trade Triggered Badge */}
      {alert.has_trade && (
        <span className="px-2.5 py-1 rounded-full bg-emerald-500/20 text-emerald-700 dark:text-emerald-400 border border-emerald-500/30 text-xs font-bold whitespace-nowrap">
          ✓ Trade Triggered
        </span>
      )}

      {/* Price Badge */}
      {alert.price !== null && (
        <span className="px-2.5 py-1 rounded-full bg-indigo-500/20 text-white border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap">
          ${alert.price.toFixed(2)}
        </span>
      )}
    </div>
  )
}
