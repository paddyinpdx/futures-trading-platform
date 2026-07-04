import type { Alert } from '@/api/types'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn, toTitleCase } from '@/lib/utils'
import { getAlertTypeBadgeClasses, isSPX0DTESource } from '@/utils/alertTypes'
import { FileText } from 'lucide-react'
import { useState } from 'react'
import { QualificationTable } from './QualificationTable'

interface AlertCardProps {
  alert: Alert
}

// NWC/Wyckoff-style raw TF ("5"/"15"/"60"/…) → display label for the alert body.
const TF_DISPLAY: Record<string, string> = {
  '1': '1m',
  '5': '5m',
  '15': '15m',
  '30': '30m',
  '60': '1H',
  '240': '4H',
}

const TRADE_ALERT_SOURCES = new Set([
  'FVGREV',
  'FVGCBO',
  'NWC',
  'VMVTREG',
  'LRCTAG',
  'HTFPVTSWP',
  'EMATAG',
  // Companion (TTS/push only, never trades) — uses the source-based badge.
  'WYCKSWP',
  'QM',
  '3HL',
  '3LH',
  'HREV',
  'TRC',
  // Native confluence engine advisory alerts (never trades) — source-based badge.
  'CONF',
  // Native scenario detector — Prior-RTH Failed Breakout (never trades).
  'PRTHFB',
])

// Alert/zone TVIDs are 6, 10 (yyMMddHHmm), or 12 digits (matches the backend
// _TVID_RE). A bare 6-digit-only check mis-detects the real 10-digit ids.
const isTvidSegment = (s: string | undefined): boolean => /^(\d{6}|\d{10}|\d{12})$/.test(s ?? '')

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

  // Trade alerts carry direction in `bias` (bullish/bearish); trades use
  // `direction` (long/short). Accept either so this card renders uniformly.
  const dirOrBias = alert.direction ?? alert.bias ?? null
  const isBullish = dirOrBias === 'long' || dirOrBias === 'bullish'
  const isBearish = dirOrBias === 'short' || dirOrBias === 'bearish'
  const msg = (alert.message || '').toLowerCase()

  // Parse qualification_details if it's a JSON string
  const qualificationDetails = alert.qualification_details
    ? typeof alert.qualification_details === 'string'
      ? JSON.parse(alert.qualification_details)
      : alert.qualification_details
    : null

  // For trade alerts, use the shared alert type map
  const isTradeAlert = TRADE_ALERT_SOURCES.has(alert.source?.toUpperCase?.() ?? '')
    || isSPX0DTESource(alert.source)

  // Determine alert style based on source (trade alerts) or message content (other alerts)
  const getAlertStyle = (): AlertStyle => {
    // Trade alerts: use source-based badge with direction-tinted background
    if (isTradeAlert) {
      const badge = getAlertTypeBadgeClasses(alert.source, dirOrBias)
      // CONF badge shows the confluence grade ("CONF A+"). The message is
      // GRADE|DIR|input|input|… so the grade is the first pipe segment; the body
      // (the input level names) renders from parts.slice(2) in the generic path.
      let label = badge.label
      if (alert.source?.toUpperCase() === 'CONF') {
        const grade = (alert.message || '').split('|')[0]?.trim()
        if (['A+', 'A', 'B+', 'B'].includes(grade)) label = `CONF ${grade}`
      }
      return {
        badge: {
          icon: badge.icon,
          label,
          color: cn(badge.bgColor, badge.textColor, badge.borderColor),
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
            'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap',
            style.badge.color,
          )}
          style={{
            border: `3px solid ${isBullish ? '#16a34a' : isBearish ? '#dc2626' : '#64748b'}`,
          }}
        >
          {style.badge.icon}
          <span className='ml-1'>{style.badge.label}</span>
        </span>
      )}

      {/* Message body + ID badges for trade alerts */}
      {(() => {
        const badgeClass =
          'px-1.5 py-0.5 rounded text-[10px] font-mono text-muted-foreground/50 whitespace-nowrap hover:text-muted-foreground transition-colors cursor-pointer'
        const alertIdBadge = (
          <button
            onClick={() => navigator.clipboard.writeText(alert.id)}
            className={badgeClass}
            title={`Click to copy: ${alert.id}`}
          >
            Alert ID: {alert.id.split('-')[0]}
          </button>
        )
        if (!isTradeAlert) {
          return <span className='flex-1 min-w-0 font-medium'>{alert.message}</span>
        }
        if (!alert.message?.includes('|')) {
          // Native trade-alert messages (EMATAG) aren't pipe-delimited. Drop the
          // source+direction prefix (already shown in the badge + bg tint) and
          // still expose the copyable Alert ID.
          const body = alert.source?.toUpperCase() === 'EMATAG'
            ? (alert.message || '').replace(/^EMATAG\s+(?:bullish|bearish)\s+—\s+tag\s+/i, '')
            : alert.message
          return (
            <>
              <span className='flex-1 min-w-0 font-medium'>{body}</span>
              <span className='flex items-center gap-1.5 shrink-0'>{alertIdBadge}</span>
            </>
          )
        }
        // Split off the trailing JSON metadata blob (FVGREV/FVGCBO structural
        // payload) so it renders behind a hover badge instead of as raw text.
        let jsonMeta: Record<string, unknown> | null = null
        let messageBody = alert.message
        const jsonStart = alert.message.indexOf('|{')
        if (jsonStart !== -1) {
          try {
            jsonMeta = JSON.parse(alert.message.slice(jsonStart + 1)) as Record<string, unknown>
            messageBody = alert.message.slice(0, jsonStart)
          } catch {
            jsonMeta = null
          }
        }
        const parts = messageBody.split('|')
        const hasTvid = parts.length >= 2 && isTvidSegment(parts[1])
        const isFvgrev = alert.source?.toUpperCase() === 'FVGREV'

        // Strip SOURCE, TVID (if present), and TICKER from the front
        const bodyParts = parts.slice(hasTvid ? 3 : 2)
        // For FVGREV: also strip the zone TVID from the last segment
        if (isFvgrev && bodyParts.length > 0 && isTvidSegment(bodyParts[bodyParts.length - 1])) {
          bodyParts.pop()
        }
        // For SPX 0DTE variants: strip direction + pattern text (both shown in badge)
        if (isSPX0DTESource(alert.source) && bodyParts.length >= 2) {
          bodyParts.splice(0, 2)
        }
        // For LRCTAG: bg color carries direction, price badge carries the trigger
        // price — drop both leading tokens. What remains is the σ-band context
        // (side, trigger_mult, tf, close, slope_dir, trend_strength, mid, dev, …).
        if (alert.source?.toUpperCase() === 'LRCTAG' && bodyParts.length >= 2) {
          bodyParts.splice(0, 2)
        }
        // For NWC: badge carries the source, bg carries direction. The useful body is
        // the formation LABEL + detecting TF (NWC|TVID|TICKER|SUBTYPE|DIR|LABEL|O|H|L|C|TF[|p1]).
        if (alert.source?.toUpperCase() === 'NWC') {
          bodyParts.length = 0
          const label = parts[hasTvid ? 5 : 4]
          const tf = TF_DISPLAY[parts[hasTvid ? 10 : 9]]
          if (label) bodyParts.push(tf ? `${label} · ${tf}` : label)
        }
        // For WYCKSWP/QM: arrow + bg carry direction. The useful body is the
        // formation LABEL (SOURCE|TVID|TICKER|DIR|LABEL|O|H|L|C|{json}).
        if (
          alert.source?.toUpperCase() === 'WYCKSWP'
          || alert.source?.toUpperCase() === 'QM'
        ) {
          bodyParts.length = 0
          const label = parts[hasTvid ? 4 : 3]
          if (label) bodyParts.push(label)
        }
        // For 3HL/3LH/HREV: badge + bg carry direction. The useful body is the
        // formation LABEL + detecting TF — same payload shape for all three
        // (SRC|TVID|TICKER|DIR|LABEL|PRICE|TF[|P1]). HREV's LABEL is the stage
        // phrase ("possible H pattern forming" / "H pattern confirmed").
        if (['3HL', '3LH', 'HREV'].includes(alert.source?.toUpperCase() ?? '')) {
          bodyParts.length = 0
          const label = parts[hasTvid ? 4 : 3]
          const tf = TF_DISPLAY[parts[hasTvid ? 6 : 5]]
          if (label) bodyParts.push(tf ? `${label} · ${tf}` : label)
        }
        // For TRC: icon (🐂/🐻) + bg carry direction. Show price + the trigger
        // token (initial/re-entry) so re-entries are distinguishable on the row
        // (TRC|TVID|TICKER|DIR|PRICE|TRIGGER).
        if (alert.source?.toUpperCase() === 'TRC') {
          bodyParts.length = 0
          const price = parts[hasTvid ? 4 : 3]
          const trigger = parts[hasTvid ? 5 : 4]
          if (price) bodyParts.push(price)
          if (trigger) bodyParts.push(trigger)
        }
        // Sources where bg color already conveys direction — drop the
        // leading direction token from the displayed body.
        const stripDirSources = new Set([
          'VMVTREG',
          'HTFPVTSWP',
          'FVGREV',
        ])
        if (stripDirSources.has(alert.source?.toUpperCase() ?? '') && bodyParts.length >= 1) {
          bodyParts.shift()
        }

        // Alert TVID (second segment, present when hasTvid)
        const alertTid = hasTvid ? parts[1] : null
        // FVGREV only: zone TVID (last segment)
        const displayTvid = isFvgrev
          ? (parts.length > 0 && isTvidSegment(parts[parts.length - 1])
            ? parts[parts.length - 1]
            : null)
          : (hasTvid ? parts[1] : null)

        const zoneIdDisplay = alert.zone_id != null ? String(alert.zone_id) : 'NULL'

        return (
          <>
            <span className='flex-1 min-w-0 font-medium'>
              {bodyParts.join('|')}
              {jsonMeta && (
                <TooltipProvider delayDuration={100}>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <span
                        className={cn(
                          badgeClass,
                          'ml-1.5 align-middle border border-border/40 hover:border-border',
                        )}
                      >
                        JSON
                      </span>
                    </TooltipTrigger>
                    <TooltipContent
                      side='bottom'
                      align='start'
                      className='max-w-md overflow-auto border-zinc-700 bg-zinc-900 p-0 text-zinc-100'
                    >
                      <pre className='p-3 font-mono text-[11px] leading-relaxed whitespace-pre'>
                        {JSON.stringify(jsonMeta, null, 2)}
                      </pre>
                    </TooltipContent>
                  </Tooltip>
                </TooltipProvider>
              )}
            </span>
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
              {alertIdBadge}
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
      {/* Priority: 1. Skipped, 2. Pending limit retrace, 3. Pending approval, 4. Pending LMT entry, 5. Traded, 6. Cancelled, 7. Error (qualified but no outcome) */}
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
                ? (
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
              <span className={cn('text-xs whitespace-nowrap', reasonDisplay.color)}>
                {reasonDisplay.text}
              </span>
            </div>
          )
        })()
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
        : alert.pending_approval
        ? (
          <button
            onClick={() => hasQualTrace && setShowQualification(true)}
            title='Awaiting operator approval — alert fired during the approval window'
            className={cn(
              'px-2.5 py-1 rounded-full bg-emerald-500/20 text-emerald-700 dark:text-emerald-400 border border-emerald-500/30 text-xs font-bold whitespace-nowrap',
              hasQualTrace
                ? 'cursor-pointer hover:bg-emerald-500/30 transition-colors'
                : 'cursor-default',
            )}
          >
            <span className='text-yellow-400'>⚠</span> Trade (AR)
          </button>
        )
        : alert.pending_entry
        ? (
          <button
            onClick={() => hasQualTrace && setShowQualification(true)}
            title='Approved — LMT entry order resting at IBKR, awaiting fill'
            className={cn(
              'px-2.5 py-1 rounded-full bg-sky-500/20 text-sky-700 dark:text-sky-400 border border-sky-500/30 text-xs font-bold whitespace-nowrap',
              hasQualTrace
                ? 'cursor-pointer hover:bg-sky-500/30 transition-colors'
                : 'cursor-default',
            )}
          >
            Trade (Pending)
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
        : alert.cancelled
        ? (
          <button
            onClick={() => hasQualTrace && setShowQualification(true)}
            title='A trade opened from this alert but was cancelled before filling (e.g. approval not granted, or a pending entry cancelled) — no position was held'
            className={cn(
              'px-2.5 py-1 rounded-full bg-rose-500/20 text-rose-600 dark:text-rose-400 border border-rose-500/30 text-xs font-bold whitespace-nowrap',
              hasQualTrace
                ? 'cursor-pointer hover:bg-rose-500/30 transition-colors'
                : 'cursor-default',
            )}
          >
            Trade (Cancelled)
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
