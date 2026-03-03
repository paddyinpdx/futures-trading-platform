import type { Alert } from '@/api/types'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { getAlertTypeBadgeClasses } from '@/utils/alertTypes'
import { useState } from 'react'
import { QualificationTable } from './QualificationTable'

interface AlertCardProps {
  alert: Alert
}

const TRADE_ALERT_SOURCES = new Set(['REV', 'REVM', 'MAC', 'ORB', 'HLS', 'FVGREV', 'FVGMO'])

function getSkipReasonDisplay(reason: string): { text: string; color: string } {
  if (reason === 'outside_market_hours') {
    return { text: 'outside market hours', color: 'text-amber-400' }
  }
  if (reason.startsWith('outside_allowed_window')) {
    return { text: 'outside allowed window', color: 'text-amber-400' }
  }
  if (reason === 'past_last_entry_time_during_rth') {
    return { text: 'past last entry time', color: 'text-amber-400' }
  }
  if (reason.startsWith('opposing_conviction')) {
    return { text: 'opposing conviction', color: 'text-orange-400' }
  }
  if (reason.includes('congestion')) {
    return { text: 'level congestion', color: 'text-yellow-400' }
  }
  if (reason.includes('ticker') && reason.includes('not_allowed')) {
    return { text: 'ticker not allowed', color: 'text-slate-400' }
  }
  if (reason.includes('ticker_mismatch') || reason.includes('alert_ticker')) {
    return { text: 'ticker mismatch', color: 'text-slate-400' }
  }
  if (reason.startsWith('max_trades')) {
    return { text: 'max trades reached', color: 'text-violet-400' }
  }
  if (reason === 'rev_as_exit') {
    return { text: 'rev as exit', color: 'text-cyan-400' }
  }
  if (reason.startsWith('alert_type_disabled')) {
    return { text: 'alert type disabled', color: 'text-slate-400' }
  }
  if (reason === 'no_price_available') {
    return { text: 'no price available', color: 'text-zinc-400' }
  }
  if (reason.startsWith('no_') || reason.startsWith('trade_open')) {
    return { text: reason.replace(/_/g, ' '), color: 'text-zinc-400' }
  }
  // Unknown reason — show unaltered in white
  return { text: reason, color: 'text-white' }
}

interface AlertStyle {
  badge?: { icon: string; label: string; color: string }
  borderColor: string
  bgColor: string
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

  // For trade alerts, use the shared alert type map
  const isTradeAlert = TRADE_ALERT_SOURCES.has(alert.source?.toUpperCase?.() ?? '')

  // Determine alert style based on source (trade alerts) or message content (other alerts)
  const getAlertStyle = (): AlertStyle => {
    // Trade alerts: use source-based badge with direction-tinted background
    if (isTradeAlert) {
      const badge = getAlertTypeBadgeClasses(alert.source, alert.direction)
      return {
        badge: {
          icon: badge.icon,
          label: badge.label,
          color: cn(badge.bgColor, badge.textColor, 'border', badge.borderColor),
        },
        borderColor: isBullish ? 'border-l-green-500' : 'border-l-red-500',
        bgColor: isBullish ? 'bg-green-500/5' : 'bg-red-500/5',
      }
    }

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

    // Bullish/Bearish fallback for non-trade alerts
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

  const hasQualTrace = !!qualificationDetails?.qualification_trace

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
          {style.badge.icon}
          <span className='ml-1'>{style.badge.label}</span>
        </span>
      )}

      {/* Message — strip source|ticker prefix for trade alerts since they're shown as badges */}
      <span className='flex-1 min-w-0 font-medium'>
        {isTradeAlert && alert.message?.includes('|')
          ? alert.message.split('|').slice(2).join('|')
          : alert.message}
      </span>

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

      {/* Qualification Table Dialog */}
      {hasQualTrace && (
        <QualificationTable
          trace={qualificationDetails.qualification_trace}
          isOpen={showQualification}
          onClose={() => setShowQualification(false)}
          ticker={alert.ticker}
        />
      )}

      {/* Trade Badge - shows trade status for qualified alerts */}
      {/* Priority: 1. Blocked/Ignored (skip reason), 2. Pending approval, 3. Traded, 4. Error (qualified but no outcome) */}
      {/* Blocked (red) = went through qualification but was rejected (has qualification_details with action=skip) */}
      {/* Ignored (gray) = rejected before qualification (no qualification_details or early rejection) */}
      {alert.trade_skip_reason
        ? (() => {
          const reasonDisplay = getSkipReasonDisplay(alert.trade_skip_reason)
          return (
            <div className='flex items-center gap-2 shrink-0'>
              {qualificationDetails?.action === 'skip'
                ? (
                  <button
                    onClick={() => hasQualTrace && setShowQualification(true)}
                    className={cn(
                      'px-2.5 py-1 rounded-full bg-red-500/20 text-red-600 dark:text-red-400 border border-red-500/30 text-xs font-bold whitespace-nowrap',
                      hasQualTrace
                        ? 'cursor-pointer hover:bg-red-500/30 transition-colors'
                        : 'cursor-default',
                    )}
                  >
                    ⊘ Blocked
                  </button>
                )
                : (
                  <span className='px-2.5 py-1 rounded-full bg-zinc-500/20 text-zinc-400 border border-zinc-500/30 text-xs font-bold whitespace-nowrap'>
                    ⊘ Ignored
                  </span>
                )}
              {qualificationDetails?.congestion_levels
                ? (
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span
                          className={cn(
                            'text-xs whitespace-nowrap cursor-help',
                            reasonDisplay.color,
                          )}
                        >
                          {reasonDisplay.text}
                        </span>
                      </TooltipTrigger>
                      <TooltipContent
                        side='bottom'
                        className='bg-zinc-700 text-white border-zinc-600'
                      >
                        <ul className='text-xs space-y-0.5'>
                          {(qualificationDetails.congestion_levels as Array<
                            { name: string; price: number; created_at: string | null }
                          >).map((
                            level: { name: string; price: number; created_at: string | null },
                            i: number,
                          ) => (
                            <li key={i}>
                              {level.name} @ ${level.price.toFixed(2)}
                              {level.created_at
                                && ` (${
                                  new Date(level.created_at).toLocaleTimeString('en-US', {
                                    hour: 'numeric',
                                    minute: '2-digit',
                                  })
                                })`}
                            </li>
                          ))}
                        </ul>
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                )
                : qualificationDetails?.opposing_conviction_details
                ? (() => {
                  const cf = qualificationDetails.opposing_conviction_details as {
                    bull_ratio: number | null
                    bear_ratio: number | null
                    candle_time: string
                  }
                  const candleTime = cf.candle_time
                    ? new Date(cf.candle_time).toLocaleTimeString('en-US', {
                      hour: 'numeric',
                      minute: '2-digit',
                    })
                    : null
                  return (
                    <>
                      <span className={cn('text-xs whitespace-nowrap', reasonDisplay.color)}>
                        {reasonDisplay.text}
                      </span>
                      <span className='text-xs whitespace-nowrap text-zinc-400'>
                        {cf.bear_ratio != null && `bear ${Math.round(cf.bear_ratio * 100)}%`}
                        {cf.bear_ratio != null && cf.bull_ratio != null && ' · '}
                        {cf.bull_ratio != null && `bull ${Math.round(cf.bull_ratio * 100)}%`}
                      </span>
                      {candleTime && (
                        <span className='text-xs whitespace-nowrap text-zinc-500'>
                          @ {candleTime}
                        </span>
                      )}
                    </>
                  )
                })()
                : (
                  <span className={cn('text-xs whitespace-nowrap', reasonDisplay.color)}>
                    {reasonDisplay.text}
                  </span>
                )}
            </div>
          )
        })()
        : alert.trade_approval_required
        ? (
          <button
            onClick={() => hasQualTrace && setShowQualification(true)}
            className={cn(
              'px-2.5 py-1 rounded-full bg-orange-500/20 text-orange-600 dark:text-orange-400 border border-orange-500/30 text-xs font-bold whitespace-nowrap',
              hasQualTrace
                ? 'cursor-pointer hover:bg-orange-500/30 transition-colors'
                : 'cursor-default',
            )}
          >
            ! Pending
          </button>
        )
        : (alert.has_trade || alert.traded)
        ? (
          <button
            onClick={() => hasQualTrace && setShowQualification(true)}
            className={cn(
              'px-2.5 py-1 rounded-full bg-emerald-500/20 text-emerald-700 dark:text-emerald-400 border border-emerald-500/30 text-xs font-bold whitespace-nowrap',
              hasQualTrace
                ? 'cursor-pointer hover:bg-emerald-500/30 transition-colors'
                : 'cursor-default',
            )}
          >
            ✓ Trade
          </button>
        )
        : (qualificationDetails?.action === 'trade')
        ? (
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <span className='px-2.5 py-1 rounded-full bg-amber-500/20 text-amber-600 dark:text-amber-400 border border-amber-500/30 text-xs font-bold whitespace-nowrap'>
                  ⚠ Error
                </span>
              </TooltipTrigger>
              <TooltipContent side='bottom' className='bg-zinc-700 text-white border-zinc-600'>
                Qualified for trade but no trade outcome recorded
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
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
