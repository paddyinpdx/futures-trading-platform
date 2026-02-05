import type { Alert } from '@/api/types'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { Info } from 'lucide-react'
import { useState } from 'react'
import { QualificationTable } from './QualificationTable'

interface AlertCardProps {
  alert: Alert
}

interface AlertStyle {
  badge?: { icon: string; label: string; color: string }
  borderColor: string
  bgColor: string
}

// Map confidence level to badge colors
function getConfidenceBadgeClass(level: 'excellent' | 'good' | 'poor' | null | undefined): string {
  switch (level) {
    case 'excellent':
      return 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30'
    case 'good':
      return 'bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 border-yellow-500/30'
    case 'poor':
      return 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30'
    default:
      return 'bg-gray-500/20 text-gray-700 dark:text-gray-400 border-gray-500/30'
  }
}

// Get confidence level from raw score (for raw score badge only)
function getRawScoreLevel(score: number | null | undefined): 'excellent' | 'good' | 'poor' | null {
  if (score == null) return null
  if (score >= 75) return 'excellent'
  if (score >= 50) return 'good'
  return 'poor'
}

export function AlertCard({ alert }: AlertCardProps) {
  const [showQualification, setShowQualification] = useState(false)

  const date = new Date(alert.timestamp)
  const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
  const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })

  // Handle both normalized (long/short) and legacy (bullish/bearish) direction values
  const isBullish = alert.direction === 'long' || alert.direction === 'bullish'
  const isBearish = alert.direction === 'short' || alert.direction === 'bearish'
  const msg = (alert.message || '').toLowerCase()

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
        badge: {
          icon: '✨',
          label: 'Golden Cross',
          color: 'bg-yellow-500/20 text-yellow-600 dark:text-yellow-400 border-yellow-500/30',
        },
        borderColor: 'border-l-yellow-500',
        bgColor: 'bg-yellow-500/5',
      }
    }

    // Death Cross
    if (msg.includes('death cross')) {
      return {
        badge: {
          icon: '💀',
          label: 'Death Cross',
          color: 'bg-gray-500/20 text-gray-700 dark:text-gray-300 border-gray-500/30',
        },
        borderColor: 'border-l-gray-500',
        bgColor: 'bg-gray-500/5',
      }
    }

    // Opening Range Breakout
    if (msg.includes('orb|')) {
      const orbColor = isBullish
        ? 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30'
        : 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30'
      return {
        badge: { icon: '🎆', label: 'ORB', color: orbColor },
        borderColor: isBullish ? 'border-l-green-500' : 'border-l-red-500',
        bgColor: isBullish ? 'bg-green-500/5' : 'bg-red-500/5',
      }
    }

    // HLS - Prior RTH High/Low Scalp (internal level touch alerts)
    if (msg.includes('hls|')) {
      const hlsColor = isBullish
        ? 'bg-teal-500/20 text-teal-700 dark:text-teal-400 border-teal-500/30'
        : 'bg-amber-500/20 text-amber-700 dark:text-amber-400 border-amber-500/30'
      return {
        badge: { icon: '📍', label: 'HLS', color: hlsColor },
        borderColor: isBullish ? 'border-l-teal-500' : 'border-l-amber-500',
        bgColor: isBullish ? 'bg-teal-500/5' : 'bg-amber-500/5',
      }
    }

    // VWAP proximity
    if (msg.includes('vwap')) {
      return {
        badge: {
          icon: '〰️',
          label: 'Near VWAP',
          color: 'bg-cyan-500/20 text-cyan-700 dark:text-cyan-400 border-cyan-500/30',
        },
        borderColor: 'border-l-cyan-500',
        bgColor: 'bg-cyan-500/5',
      }
    }

    // SMA/EMA proximity
    if (msg.includes('sma') || msg.includes('ema')) {
      return {
        badge: {
          icon: '📊',
          label: 'Near MA',
          color: 'bg-purple-500/20 text-purple-700 dark:text-purple-400 border-purple-500/30',
        },
        borderColor: 'border-l-purple-500',
        bgColor: 'bg-purple-500/5',
      }
    }

    // Level approaches
    if (msg.includes('approach')) {
      return {
        badge: {
          icon: '📍',
          label: 'Approaching',
          color: 'bg-orange-500/20 text-orange-700 dark:text-orange-400 border-orange-500/30',
        },
        borderColor: 'border-l-orange-500',
        bgColor: 'bg-orange-500/5',
      }
    }

    // Breaks
    if (msg.includes('broke')) {
      return {
        badge: {
          icon: '💥',
          label: 'Breakout',
          color: 'bg-pink-500/20 text-pink-700 dark:text-pink-400 border-pink-500/30',
        },
        borderColor: 'border-l-pink-500',
        bgColor: 'bg-pink-500/5',
      }
    }

    // Bounces
    if (msg.includes('bounce')) {
      return {
        badge: {
          icon: '↩️',
          label: 'Bounce',
          color: 'bg-teal-500/20 text-teal-700 dark:text-teal-400 border-teal-500/30',
        },
        borderColor: 'border-l-teal-500',
        bgColor: 'bg-teal-500/5',
      }
    }

    // Reclaim
    if (msg.includes('reclaim')) {
      return {
        badge: {
          icon: '🔄',
          label: 'Reclaimed',
          color: 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-400 border-emerald-500/30',
        },
        borderColor: 'border-l-emerald-500',
        bgColor: 'bg-emerald-500/5',
      }
    }

    // Momentum
    if (msg.includes('momentum')) {
      const momentumIcon = isBullish ? '🚀' : '⬇️'
      const momentumLabel = isBullish ? 'Bull Momentum' : 'Bear Momentum'
      return {
        badge: {
          icon: momentumIcon,
          label: momentumLabel,
          color: isBullish
            ? 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30'
            : 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30',
        },
        borderColor: isBullish ? 'border-l-green-500' : 'border-l-red-500',
        bgColor: isBullish ? 'bg-green-500/5' : 'bg-red-500/5',
      }
    }

    // Bullish/Bearish trade alerts
    if (isBullish) {
      return {
        badge: {
          icon: '🐂',
          label: 'Bullish',
          color: 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30',
        },
        borderColor: 'border-l-green-500',
        bgColor: 'bg-green-500/5',
      }
    }

    if (isBearish) {
      return {
        badge: {
          icon: '🐻',
          label: 'Bearish',
          color: 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30',
        },
        borderColor: 'border-l-red-500',
        bgColor: 'bg-red-500/5',
      }
    }

    // Default for other alerts
    return {
      badge: {
        icon: '📢',
        label: 'Alert',
        color: 'bg-blue-500/20 text-blue-700 dark:text-blue-400 border-blue-500/30',
      },
      borderColor: 'border-l-blue-500',
      bgColor: 'bg-blue-500/5',
    }
  }

  const style = getAlertStyle()

  return (
    <div
      className={cn(
        'flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all',
        style.borderColor,
        style.bgColor,
      )}
    >
      {/* DateTime */}
      <span className='text-xs text-muted-foreground font-mono whitespace-nowrap'>
        {dateStr} {timeStr}
      </span>

      {/* Ticker Badge */}
      <span className='px-2 py-0.5 rounded-md bg-slate-500/20 text-slate-700 dark:text-slate-300 border border-slate-500/30 text-xs font-bold whitespace-nowrap'>
        {alert.ticker}
      </span>

      {/* Alert Type Badge */}
      {style.badge && (
        <span
          className={cn(
            'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
            style.badge.color,
          )}
        >
          {style.badge.icon} {style.badge.label}
        </span>
      )}

      {/* Message */}
      <span className='flex-1 min-w-0 font-medium'>{alert.message}</span>

      {/* Alert ID Badge */}
      <button
        onClick={() => {
          navigator.clipboard.writeText(alert.id)
        }}
        className='px-1.5 py-0.5 rounded text-[10px] font-mono text-muted-foreground/50 whitespace-nowrap hover:text-muted-foreground transition-colors cursor-pointer'
        title={`Click to copy: ${alert.id}`}
      >
        ID: {alert.id.split('-')[0]}
      </button>

      {/* Confidence Badge with Qualification Details */}
      {(alert.raw_score !== null && alert.raw_score !== undefined && alert.raw_score > 0) && (
        <TooltipProvider>
          <div className='flex items-center gap-1.5'>
            {/* Raw Confidence */}
            <span
              className={cn(
                'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
                getConfidenceBadgeClass(getRawScoreLevel(alert.raw_score)),
              )}
            >
              {alert.raw_score}
            </span>

            {/* Arrow */}
            <span
              className={cn(
                'text-xs font-bold',
                (alert.qualified_score ?? 0) > (alert.raw_score ?? 0) && 'text-green-500',
                (alert.qualified_score ?? 0) < (alert.raw_score ?? 0) && 'text-red-500',
                (alert.qualified_score ?? 0) === (alert.raw_score ?? 0) && 'text-gray-500',
              )}
            >
              →
            </span>

            {/* Qualified Confidence - uses API-provided confidence_level */}
            <span
              className={cn(
                'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
                getConfidenceBadgeClass(alert.confidence_level),
              )}
            >
              {alert.qualified_score ?? 0}
            </span>

            {/* Info Icon - Click to view qualification details */}
            {qualificationDetails?.qualification_trace && (
              <button
                onClick={() => setShowQualification(true)}
                className='inline-flex items-center justify-center w-4 h-4 rounded-full bg-blue-500/20 text-blue-600 cursor-pointer hover:bg-blue-500/30 transition-colors'
                title='View qualification details'
              >
                <Info className='w-3 h-3' />
              </button>
            )}
          </div>
        </TooltipProvider>
      )}

      {/* Qualification Table Dialog */}
      {qualificationDetails?.qualification_trace && (
        <QualificationTable
          trace={qualificationDetails.qualification_trace}
          isOpen={showQualification}
          onClose={() => setShowQualification(false)}
          ticker={alert.ticker}
        />
      )}

      {/* Trade Badge - shows trade status for qualified alerts */}
      {/* Priority: 1. Blocked/Ignored (skip reason), 2. Pending approval, 3. Traded */}
      {/* trade_skip_reason takes priority - if blocked, show that even if a trade exists from previous run */}
      {/* Blocked (red) = went through qualification but was rejected (has qualification_details with action=skip) */}
      {/* Ignored (gray) = rejected before qualification (no qualification_details or early rejection) */}
      {alert.trade_skip_reason
        ? (
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                {qualificationDetails?.action === 'skip'
                  ? (
                    <span className='px-2.5 py-1 rounded-full bg-red-500/20 text-red-600 dark:text-red-400 border border-red-500/30 text-xs font-bold whitespace-nowrap cursor-pointer'>
                      ⊘ Blocked
                    </span>
                  )
                  : (
                    <span className='px-2.5 py-1 rounded-full bg-zinc-500/20 text-zinc-400 border border-zinc-500/30 text-xs font-bold whitespace-nowrap cursor-pointer'>
                      ⊘ Ignored
                    </span>
                  )}
              </TooltipTrigger>
              <TooltipContent side='bottom' className='bg-zinc-700 text-white border-zinc-600'>
                {alert.trade_skip_reason.replace(/_/g, ' ')}
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
        )
        : (alert.has_trade || alert.traded)
        ? (
          alert.trade_approval_required
            ? (
              <span className='px-2.5 py-1 rounded-full bg-orange-500/20 text-orange-600 dark:text-orange-400 border border-orange-500/30 text-xs font-bold whitespace-nowrap'>
                ! Pending
              </span>
            )
            : (
              <span className='px-2.5 py-1 rounded-full bg-emerald-500/20 text-emerald-700 dark:text-emerald-400 border border-emerald-500/30 text-xs font-bold whitespace-nowrap'>
                ✓ Trade
              </span>
            )
        )
        : null}

      {/* Price Badge */}
      {alert.price != null && (
        <span className='px-2.5 py-1 rounded-full bg-indigo-500/20 text-white border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap'>
          ${Number(alert.price).toFixed(2)}
        </span>
      )}
    </div>
  )
}
