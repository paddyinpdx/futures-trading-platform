import type { Alert } from '@/api/types'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn, formatLevelDisplayName, toTitleCase } from '@/lib/utils'
import { getAlertTypeBadgeClasses, isBBREVSource } from '@/utils/alertTypes'
import { FileText } from 'lucide-react'
import { useState } from 'react'
import { QualificationTable } from './QualificationTable'

interface AlertCardProps {
  alert: Alert
}

const TRADE_ALERT_SOURCES = new Set(['REV', 'REVM', 'MAC', 'FVGREV', 'PWR', 'PIN', 'VREV', 'RCLM'])

interface CongestionLevel {
  name: string
  price: number
  tier: number
  distance: number
  created_at: string | null
}

function CongestionTooltip(
  { levels, onClick, hasQualTrace }: {
    levels: CongestionLevel[]
    onClick: () => void
    hasQualTrace: boolean
  },
) {
  return (
    <TooltipProvider delayDuration={200}>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            onClick={onClick}
            className={cn(
              'px-2.5 py-1 rounded-full bg-blue-500/20 text-blue-600 dark:text-blue-400 border border-blue-500/30 text-xs font-bold whitespace-nowrap',
              hasQualTrace
                ? 'cursor-pointer hover:bg-blue-500/30 transition-colors'
                : 'cursor-default',
            )}
          >
            Skipped
          </button>
        </TooltipTrigger>
        <TooltipContent
          side='bottom'
          align='start'
          className='p-3 bg-blue-600 text-white border-blue-700'
        >
          <ul className='text-xs space-y-0.5'>
            {levels.map((level, i) => (
              <li key={i}>
                {formatLevelDisplayName(level.name)} @ ${level.price.toFixed(2)}{' '}
                ({level.distance.toFixed(1)} pts away)
                {level.created_at
                  && ` — ${
                    new Date(level.created_at).toLocaleTimeString('en-US', {
                      hour: '2-digit',
                      minute: '2-digit',
                      hour12: false,
                    })
                  }`}
              </li>
            ))}
          </ul>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}

interface OpposingConvictionDetails {
  bull_ratio: number | null
  bear_ratio: number | null
  bull_avg: number | null
  bear_avg: number | null
  threshold: number
  mode: string
}

function OpposingConvictionTooltip(
  { skipReason, details, onClick, hasQualTrace }: {
    skipReason: string
    details: OpposingConvictionDetails
    onClick: () => void
    hasQualTrace: boolean
  },
) {
  const bearsBlocking = skipReason.includes('bears')
  const thresholdPct = Math.round(details.threshold * 100)

  let tooltipText: string
  if (details.mode === 'ratio' && details.bull_avg != null && details.bear_avg != null) {
    const tradeAvg = bearsBlocking ? details.bull_avg : details.bear_avg
    const ratioPct = tradeAvg > 0.001
      ? Math.round((bearsBlocking ? details.bear_avg! : details.bull_avg!) / tradeAvg * 100)
      : 0
    tooltipText =
      `Opposing side's candle body strength is ${ratioPct}% of the trade direction's. Must be below ${thresholdPct}% to allow the trade.`
  } else {
    tooltipText =
      `Opposing conviction must weaken below the configured threshold to allow the trade.`
  }

  return (
    <TooltipProvider delayDuration={200}>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            onClick={onClick}
            className={cn(
              'px-2.5 py-1 rounded-full bg-blue-500/20 text-blue-600 dark:text-blue-400 border border-blue-500/30 text-xs font-bold whitespace-nowrap',
              hasQualTrace
                ? 'cursor-pointer hover:bg-blue-500/30 transition-colors'
                : 'cursor-default',
            )}
          >
            Skipped
          </button>
        </TooltipTrigger>
        <TooltipContent
          side='bottom'
          align='start'
          className='p-3 bg-blue-600 text-white border-blue-700'
        >
          <p className='text-xs'>
            {tooltipText}
          </p>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}

function getSkipReasonDisplay(reason: string): { text: string; color: string } {
  if (reason === 'outside_market_hours') {
    return { text: 'Outside Market Hours', color: 'text-amber-400' }
  }
  if (reason.startsWith('outside_allowed_window')) {
    return { text: 'Outside Allowed Window', color: 'text-amber-400' }
  }
  if (reason === 'past_last_entry_time_during_rth') {
    return { text: 'Past Last Entry Time', color: 'text-amber-400' }
  }
  if (reason.startsWith('opposing_conviction')) {
    return { text: 'Opposing Conviction', color: 'text-orange-400' }
  }
  if (reason.includes('congestion')) {
    return { text: 'Level Congestion', color: 'text-yellow-400' }
  }
  if (reason.includes('ticker') && reason.includes('not_allowed')) {
    return { text: 'Ticker Not Allowed', color: 'text-slate-400' }
  }
  if (reason.includes('ticker_mismatch') || reason.includes('alert_ticker')) {
    return { text: 'Ticker Mismatch', color: 'text-slate-400' }
  }
  if (reason.startsWith('max_trades')) {
    return { text: 'Max Trades Reached', color: 'text-violet-400' }
  }
  if (reason.startsWith('alert_type_disabled')) {
    return { text: 'Alert Type Disabled', color: 'text-slate-400' }
  }
  if (reason.startsWith('bbrev_source_mismatch')) {
    const match = reason.match(/profile uses (\S+)/)
    return { text: match ? `Not ${match[1]}` : 'Source Mismatch', color: 'text-slate-400' }
  }
  if (reason.startsWith('bbr_past_midline')) {
    return { text: 'BB %B Past Midline', color: 'text-amber-400' }
  }
  if (reason.startsWith('unknown_alert_source')) {
    return { text: 'Unknown Source', color: 'text-slate-400' }
  }
  if (reason.startsWith('exceeds_overnight_margin')) {
    return { text: 'Overnight Margin Limit', color: 'text-amber-400' }
  }
  if (reason === 'no_price_available') {
    return { text: 'No Price Available', color: 'text-zinc-400' }
  }
  if (reason.startsWith('trade_skipped:')) {
    return {
      text: toTitleCase(reason.replace('trade_skipped:', '').trim()),
      color: 'text-zinc-400',
    }
  }
  if (reason.startsWith('no_') || reason.startsWith('trade_open')) {
    return { text: toTitleCase(reason), color: 'text-zinc-400' }
  }
  // Unknown reason — title-case the snake_case string
  return { text: toTitleCase(reason), color: 'text-white' }
}

function QualificationLogsDialog(
  { logs, isOpen, onClose, ticker, direction }: {
    logs: string[]
    isOpen: boolean
    onClose: () => void
    ticker: string
    direction: string | null
  },
) {
  const directionLabel = direction === 'long' || direction === 'bullish' ? 'LONG' : 'SHORT'
  const directionColor = direction === 'long' || direction === 'bullish'
    ? 'text-green-500'
    : 'text-red-500'

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className='max-w-2xl max-h-[80vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <DialogTitle className='flex items-center gap-2 text-base'>
            <span>Qualification Logs</span>
            <span className='text-muted-foreground'>{ticker}</span>
            <span className={directionColor}>{directionLabel}</span>
          </DialogTitle>
        </DialogHeader>

        <div className='flex-1 overflow-y-auto max-h-[55vh]'>
          <div className='space-y-1 font-mono text-sm'>
            {logs.map((log, i) => (
              <div key={i} className='flex gap-3 py-1 border-b border-border/50'>
                <span className='text-muted-foreground'>{log}</span>
              </div>
            ))}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}

interface AlertStyle {
  badge?: { icon: string; label: string; color: string }
  borderColor: string
  bgColor: string
}

export function AlertCard({ alert }: AlertCardProps) {
  const [showQualification, setShowQualification] = useState(false)
  const [showQualLogs, setShowQualLogs] = useState(false)

  const date = new Date(alert.timestamp)
  const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
  const timeStr = date.toLocaleTimeString('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })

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
    || isBBREVSource(alert.source)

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

      {/* Message body + ID badges for trade alerts */}
      {(() => {
        if (!isTradeAlert || !alert.message?.includes('|')) {return (
            <span className='flex-1 min-w-0 font-medium'>{alert.message}</span>
          )}
        const parts = alert.message.split('|')
        const hasTvid = parts.length >= 2 && /^\d{6}$/.test(parts[1])
        const isFvgrev = alert.source?.toUpperCase() === 'FVGREV'

        // Strip SOURCE, TVID (if present), and TICKER from the front
        const bodyParts = parts.slice(hasTvid ? 3 : 2)
        // For FVGREV: also strip the zone TVID from the last segment
        if (isFvgrev && bodyParts.length > 0 && /^\d{6}$/.test(bodyParts[bodyParts.length - 1])) {
          bodyParts.pop()
        }
        // For BBREV variants: strip direction + pattern text (both shown in badge)
        if (isBBREVSource(alert.source) && bodyParts.length >= 2) {
          bodyParts.splice(0, 2)
        }

        // Alert TVID (second segment, present when hasTvid)
        const alertTid = hasTvid ? parts[1] : null
        // FVGREV only: zone TVID (last segment)
        const displayTvid = isFvgrev
          ? (parts.length > 0 && /^\d{6}$/.test(parts[parts.length - 1])
            ? parts[parts.length - 1]
            : null)
          : (hasTvid ? parts[1] : null)

        const zoneIdDisplay = alert.zone_id != null ? String(alert.zone_id) : 'NULL'
        const badgeClass =
          'px-1.5 py-0.5 rounded text-[10px] font-mono text-muted-foreground/50 whitespace-nowrap hover:text-muted-foreground transition-colors cursor-pointer'

        return (
          <>
            <span className='flex-1 min-w-0 font-medium'>{bodyParts.join('|')}</span>
            <span className='flex items-center gap-1.5 shrink-0'>
              {alertTid && (
                <button
                  onClick={() => navigator.clipboard.writeText(alertTid)}
                  className={badgeClass}
                  title={`Click to copy: ${alertTid}`}
                >
                  Alert TVID: {alertTid}
                </button>
              )}
              {isFvgrev && (
                <button
                  onClick={() => navigator.clipboard.writeText(zoneIdDisplay)}
                  className={cn(
                    badgeClass,
                    alert.zone_id == null && 'text-yellow-500/70 hover:text-yellow-400',
                  )}
                  title={`Click to copy: ${zoneIdDisplay}`}
                >
                  Zone ID: {zoneIdDisplay}
                </button>
              )}
              {isFvgrev && displayTvid && (
                <button
                  onClick={() => navigator.clipboard.writeText(displayTvid)}
                  className={badgeClass}
                  title={`Click to copy: ${displayTvid}`}
                >
                  Zone TVID: {displayTvid}
                </button>
              )}
              <button
                onClick={() => navigator.clipboard.writeText(alert.id)}
                className={badgeClass}
                title={`Click to copy: ${alert.id}`}
              >
                Alert ID: {alert.id.split('-')[0]}
              </button>
            </span>
          </>
        )
      })()}

      {/* Qualification Table Dialog */}
      {hasQualTrace && (
        <QualificationTable
          trace={qualificationDetails.qualification_trace}
          isOpen={showQualification}
          onClose={() => setShowQualification(false)}
          ticker={alert.ticker}
        />
      )}

      {/* Qualification Logs Icon + Dialog */}
      {qualificationDetails?.qualification_logs
        && (qualificationDetails.qualification_logs as string[]).length > 0
        && (
          <>
            <button
              onClick={() => setShowQualLogs(true)}
              className='text-muted-foreground/60 hover:text-muted-foreground transition-colors'
              title='View qualification logs'
            >
              <FileText className='h-3.5 w-3.5' />
            </button>
            <QualificationLogsDialog
              logs={qualificationDetails.qualification_logs as string[]}
              isOpen={showQualLogs}
              onClose={() => setShowQualLogs(false)}
              ticker={alert.ticker}
              direction={alert.direction}
            />
          </>
        )}

      {/* Trade Badge - shows trade status for qualified alerts */}
      {/* Priority: 1. Skipped (skip reason), 2. Pending approval, 3. Traded, 4. Error (qualified but no outcome) */}
      {alert.trade_skip_reason === 'pending_retrace_limit'
        ? (
          <button
            onClick={() => hasQualTrace && setShowQualification(true)}
            className={cn(
              'px-2.5 py-1 rounded-full bg-cyan-500/20 text-cyan-600 dark:text-cyan-400 border border-cyan-500/30 text-xs font-bold whitespace-nowrap',
              hasQualTrace
                ? 'cursor-pointer hover:bg-cyan-500/30 transition-colors'
                : 'cursor-default',
            )}
          >
            Pending Limit
          </button>
        )
        : alert.trade_skip_reason === 'tts_only'
        ? null
        : alert.trade_skip_reason
        ? (() => {
          const reasonDisplay = getSkipReasonDisplay(alert.trade_skip_reason)
          return (
            <div className='flex items-center gap-2 shrink-0'>
              {qualificationDetails?.action === 'skip'
                ? qualificationDetails?.congestion_levels
                  ? (
                    <CongestionTooltip
                      levels={qualificationDetails.congestion_levels as CongestionLevel[]}
                      onClick={() => hasQualTrace && setShowQualification(true)}
                      hasQualTrace={hasQualTrace}
                    />
                  )
                  : qualificationDetails?.opposing_conviction_details
                  ? (
                    <OpposingConvictionTooltip
                      skipReason={alert.trade_skip_reason}
                      details={qualificationDetails
                        .opposing_conviction_details as OpposingConvictionDetails}
                      onClick={() => hasQualTrace && setShowQualification(true)}
                      hasQualTrace={hasQualTrace}
                    />
                  )
                  : (
                    <button
                      onClick={() => hasQualTrace && setShowQualification(true)}
                      className={cn(
                        'px-2.5 py-1 rounded-full bg-blue-500/20 text-blue-600 dark:text-blue-400 border border-blue-500/30 text-xs font-bold whitespace-nowrap',
                        hasQualTrace
                          ? 'cursor-pointer hover:bg-blue-500/30 transition-colors'
                          : 'cursor-default',
                      )}
                    >
                      Skipped
                    </button>
                  )
                : (
                  <span className='px-2.5 py-1 rounded-full bg-blue-500/20 text-blue-600 dark:text-blue-400 border border-blue-500/30 text-xs font-bold whitespace-nowrap'>
                    Skipped
                  </span>
                )}
              {qualificationDetails?.congestion_levels
                ? (
                  <span className='text-xs whitespace-nowrap'>
                    <span className='text-blue-400'>{reasonDisplay.text}:</span>{' '}
                    <span className={reasonDisplay.color}>
                      {(qualificationDetails.congestion_levels as CongestionLevel[])
                        .map((l: CongestionLevel) => formatLevelDisplayName(l.name))
                        .join(', ')}
                    </span>
                  </span>
                )
                : qualificationDetails?.opposing_conviction_details
                ? (() => {
                  const cf = qualificationDetails
                    .opposing_conviction_details as OpposingConvictionDetails
                  const bearsBlocking = alert.trade_skip_reason.includes('bears')
                  const opposingLabel = bearsBlocking ? 'Bears' : 'Bulls'
                  const tradeLabel = bearsBlocking ? 'Bulls' : 'Bears'

                  if (cf.mode === 'ratio' && cf.bull_avg != null && cf.bear_avg != null) {
                    const opposingAvg = bearsBlocking ? cf.bear_avg : cf.bull_avg
                    const tradeAvg = bearsBlocking ? cf.bull_avg : cf.bear_avg
                    const ratioPct = tradeAvg > 0.001 ? Math.round(opposingAvg / tradeAvg * 100) : 0
                    return (
                      <span className='text-xs whitespace-nowrap'>
                        <span className='text-white'>Opposing Conviction:</span>{' '}
                        <span className='text-red-400'>
                          {opposingLabel} {ratioPct}% of {tradeLabel}
                        </span>
                      </span>
                    )
                  }
                  // Fading mode fallback
                  const blockerRatio = bearsBlocking ? cf.bear_ratio : cf.bull_ratio
                  if (blockerRatio != null) {
                    const change = Math.round((blockerRatio - 1) * 100)
                    const changeStr = change >= 0 ? `+${change}%` : `${change}%`
                    return (
                      <span className='text-xs whitespace-nowrap'>
                        <span className='text-white'>Opposing Conviction:</span>{' '}
                        <span className='text-white'>{opposingLabel}</span>
                        <span className={blockerRatio >= 1 ? 'text-green-400' : 'text-red-400'}>
                          {changeStr}
                        </span>
                      </span>
                    )
                  }
                  return null
                })()
                : alert.trade_skip_reason?.includes('congestion')
                ? (() => {
                  // Fallback: parse level info from skip_reason string
                  // e.g. "level_congestion:prior_rth_low is 7.2 pts above"
                  const detail = alert.trade_skip_reason.replace('level_congestion:', '')
                  const nameMatch = detail.match(/^(\S+)\s+is\s+/)
                  const levelName = nameMatch ? formatLevelDisplayName(nameMatch[1]) : null
                  return (
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className='text-xs whitespace-nowrap cursor-help'>
                            <span className='text-blue-400'>{reasonDisplay.text}:</span>{' '}
                            <span className={reasonDisplay.color}>
                              {levelName || detail}
                            </span>
                          </span>
                        </TooltipTrigger>
                        <TooltipContent
                          side='bottom'
                          className='bg-zinc-700 text-white border-zinc-600'
                        >
                          <p className='text-xs'>{detail}</p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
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
        : alert.pending_limit_retracement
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
            Pending Trade at {(alert.pending_limit_retracement * 100).toFixed(1)}% Retrace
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
