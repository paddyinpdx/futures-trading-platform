import { api } from '@/api/client'
import type { Bracket, PartialExit, Position, StopInfo, Target } from '@/api/types'
import { PriceAge } from '@/components/common/PriceAge'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { cn, formatLevelDisplayName, formatPrice, SHORT_PERIOD_VWAP_LEVELS } from '@/lib/utils'
import { getAlertTypeBadgeClasses } from '@/utils/alertTypes'
import { formatExitReason, getExitReasonColor } from '@/utils/exitReasons'
import { stopDistance } from '@/utils/stopDistance'
import { AlertTriangle, FileText, Pencil } from 'lucide-react'
import { useState } from 'react'
import { PnLDisplay } from './PnLDisplay'
import { PriceTargetEditor } from './PriceTargetEditor'
import { TradeLogsDialog } from './TradeLogsDialog'

/** Check if an exit reason is for an FVG zone (tp:fvg_*) */
function isZoneExit(reason: string): boolean {
  return reason?.startsWith('tp:fvg_')
}

function isDirectionChange(reason: string): boolean {
  return reason?.endsWith('direction_change')
}

function formatClosedByRef(ref: string): { label: string; id: string } {
  if (ref.startsWith('trade:')) return { label: 'Trade', id: ref.slice(6, 14) }
  if (ref.startsWith('alert:')) return { label: 'Alert', id: ref.slice(6, 14) }
  return { label: '', id: ref.slice(0, 8) }
}

function ClosedByRefBadge({ closedByRef }: { closedByRef: string }) {
  const ref = formatClosedByRef(closedByRef)
  return (
    <span className='text-[10px] px-1.5 py-0.5 rounded bg-sky-950 text-sky-400 border border-sky-800'>
      {ref.label}: {ref.id}
    </span>
  )
}

/** Check if a target level is a zone boundary */
function isZoneLevel(level: string): boolean {
  return level?.startsWith('fvg_')
}

/** Label shown for placeholder TPs — bracket children at unreachable points
 * used to keep every IBKR bracket exactly 4-leg even when the user wants
 * fewer than 2 real TPs. Rendered as a normal green TP label so the IBKR
 * order state and the dashboard agree visually. */
const PlaceholderTpLabel = () => <span className='text-green-600'>Placeholder for No TP</span>

/** Small green pill marking a slot that has actually filled at the broker.
 * Driven by broker truth — a fill row always carries one; a pending target
 * never does. */
const FilledBadge = () => (
  <span className='px-1 py-0.5 rounded bg-green-500/10 text-green-500 border border-green-500/20 text-[10px]'>
    filled
  </span>
)

/** Zone TVID chip shown beside a zone-boundary level name (TP target or stop). */
const TvidBadge = ({ tvid }: { tvid: string }) => (
  <span className='ml-1 px-1.5 py-0.5 rounded bg-slate-700/50 border border-slate-600/30 text-[10px] font-mono text-slate-300'>
    {tvid}
  </span>
)

/** Inline blue "Edit" pill used by the TP and stop rows on open trades. */
const EditButton = ({ onClick, title }: { onClick: () => void; title: string }) => (
  <button
    onClick={onClick}
    className='px-2 py-0.5 rounded text-[10px] bg-blue-500/10 text-blue-500 hover:bg-blue-500/20 border border-blue-500/20 font-medium whitespace-nowrap'
    title={title}
  >
    Edit
  </button>
)

function ExitRow(
  { exit, isClosed, showFilledBadge }: {
    exit: PartialExit
    isClosed?: boolean
    showFilledBadge?: boolean
  },
) {
  return (
    <div className='flex items-center justify-between text-xs'>
      <div className='flex items-center gap-2'>
        <span className='text-muted-foreground'>{exit.quantity}×</span>
        <span>${formatPrice(exit.exit_price)}</span>
        <span className={getExitReasonColor(exit.exit_reason)}>
          {formatExitReason(exit.exit_reason)}
        </span>
        {isClosed && isZoneExit(exit.exit_reason) && exit.level_tvid && exit.level_tvid !== '000000'
          && (
            <span className='text-[10px] px-1.5 py-0.5 rounded bg-muted text-muted-foreground border'>
              {exit.level_tvid}
            </span>
          )}
        {isDirectionChange(exit.exit_reason) && exit.closed_by_ref && (
          <ClosedByRefBadge closedByRef={exit.closed_by_ref} />
        )}
      </div>
      <div className='flex items-center gap-2'>
        <span className={exit.points >= 0 ? 'text-green-500' : 'text-red-500'}>
          {formatPoints(exit.points)}
        </span>
        {showFilledBadge && <FilledBadge />}
      </div>
    </div>
  )
}

/** Label JSX for a take-profit slot — shared by pending target rows so a TP
 * reads the same before and after it fills. Mirrors the structural-level /
 * tentative / placeholder / custom styling from the old Targets block. */
function TargetLabel({ target }: { target: Target }) {
  const showTvid = isZoneLevel(target.level.name) && target.level.tvid
    && target.level.tvid !== '000000'

  if (target.from_ibkr) return <span className='text-green-600'>Custom (from IBKR)</span>
  if (target.origin === 'placeholder') return <PlaceholderTpLabel />
  if (target.origin === 'tentative') {
    return (
      <span className='text-yellow-500 whitespace-nowrap'>
        Tentative: {formatExitReason(`tp:${target.level.name}`)}
        {showTvid && <TvidBadge tvid={target.level.tvid!} />}
      </span>
    )
  }
  // Fixed two-target TP — render as "Fixed +60pts" using the target's points
  // field rather than the slot label ("fixed_tp1" / "fixed_tp2"), which is
  // bookkeeping not display.
  if (target.level.name === 'fixed_tp1' || target.level.name === 'fixed_tp2') {
    return (
      <span className='text-green-600'>
        Fixed +{Math.round(target.points)}pts
      </span>
    )
  }
  if (
    target.level.name && target.level.name !== 'custom' && target.level.name !== 'remainder'
  ) {
    return (
      <span className='text-green-600'>
        {formatExitReason(`tp:${target.level.name}`)}
        {showTvid && <TvidBadge tvid={target.level.tvid!} />}
        {SHORT_PERIOD_VWAP_LEVELS.has(target.level.name) && target.level.updated_at && (
          <span className='text-muted-foreground ml-1'>
            {formatLevelUpdateTime(target.level.updated_at)}
          </span>
        )}
      </span>
    )
  }
  if (target.origin === 'manual') return <span className='text-green-600'>Custom</span>
  return <span className='text-muted-foreground'>Profile</span>
}

/** A take-profit slot that hasn't filled. Same left column as ExitRow (qty ×
 * price + label) but the right column shows the *targeted* points in gray —
 * there's no broker fill yet — plus an inline edit affordance on open trades. */
function PendingTargetRow(
  { target, onEdit }: { target: Target; onEdit?: () => void },
) {
  return (
    <div className='flex items-center justify-between text-xs'>
      <div className='flex items-center gap-2'>
        <span className='text-muted-foreground'>{target.quantity}×</span>
        <span>${formatPrice(target.price)}</span>
        <TargetLabel target={target} />
      </div>
      <div className='flex items-center gap-2'>
        <span className='text-muted-foreground'>{formatPoints(target.points)}</span>
        {onEdit && <EditButton onClick={onEdit} title='Edit targets' />}
      </div>
    </div>
  )
}

/** Right-hand label for the compact stop line (level name / tightening reason /
 * operator IBKR edit / custom). Extracted from the old Targets|Stop grid. */
function StopLabel({ stop }: { stop: StopInfo }) {
  const tightening = stop.tightening_reason
  if (stop.from_ibkr) return <span className='text-red-500'>Custom (from IBKR)</span>
  if (tightening) return <span className='text-amber-500'>{formatExitReason(tightening)}</span>
  if (stop.level === 'Profile') return <span className='text-muted-foreground'>Profile</span>
  if (stop.level) {
    return (
      <span className='text-red-500'>
        {formatLevelDisplayName(stop.level)}
        {isZoneLevel(stop.level) && stop.tvid && stop.tvid !== '000000' && (
          <TvidBadge tvid={stop.tvid} />
        )}
        {SHORT_PERIOD_VWAP_LEVELS.has(stop.level) && stop.updated_at && (
          <span className='text-muted-foreground ml-1'>
            {formatLevelUpdateTime(stop.updated_at)}
          </span>
        )}
      </span>
    )
  }
  return <span className='text-red-500'>Custom</span>
}

/** One-line stop summary replacing the former two-column Targets|Stop grid —
 * the take-profit slots now live full-width above. Shows price, distance from
 * entry, and label; edit button only on open trades. */
function CompactStop(
  { position, direction, onEdit }: {
    position: Position
    direction: 'long' | 'short'
    onEdit?: () => void
  },
) {
  const stop = position.stop
  return (
    <div className='flex items-center justify-between text-xs border-t pt-2'>
      <div className='flex items-center gap-2 flex-wrap'>
        <span className='text-white'>Stop:</span>
        <span className={`font-medium ${stop?.tightening_reason ? 'text-amber-500' : ''}`}>
          {stop?.price ? `$${formatPrice(stop.price)}` : 'None'}
        </span>
        {stop?.price != null && position.entry_price != null && (() => {
          const sd = stopDistance(direction, position.entry_price, stop.price)
          return (
            <span className={sd.protecting ? 'text-green-500' : 'text-red-500'}>{sd.label}</span>
          )
        })()}
        {stop?.price != null && <StopLabel stop={stop} />}
      </div>
      {onEdit && <EditButton onClick={onEdit} title='Set stop loss' />}
    </div>
  )
}

/** Color a derived bracket state for the small badge in BracketRows. One
 * distinct color per lifecycle state (see bracket_state_derivation.py). */
function bracketStateColor(state: string): string {
  switch (state) {
    case 'open':
      return 'text-green-500 border-green-500/30 bg-green-500/10'
    case 'awaiting_entry':
      return 'text-amber-500 border-amber-500/30 bg-amber-500/10'
    case 'modifying':
      return 'text-violet-400 border-violet-500/30 bg-violet-500/10'
    case 'closing':
      return 'text-blue-400 border-blue-500/30 bg-blue-500/10'
    case 'closed':
      return 'text-slate-500 border-slate-600/30 bg-slate-700/20'
    case 'cancelled':
      return 'text-rose-400 border-rose-500/30 bg-rose-500/10'
    case 'pending':
    default:
      return 'text-slate-400 border-slate-500/30 bg-slate-500/10'
  }
}

/** "awaiting_entry" → "Awaiting Entry" for the bracket-state badge. */
function formatBracketState(state: string): string {
  return state
    .split('_')
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ')
}

/** Sub-bracket rows under each open trade. One per IBKR native bracket
 * (parent + SL + TP). Shows the derived bracket state, SL price + order id,
 * and TP price + order id. Read-only/informational — edits still go through
 * the trade-level Target/Stop blocks above. Post-migration 145: per-leg
 * status is derived server-side from keryx_orders + ibkr_orders.
 */
function BracketRows(
  { brackets, targets, stopPrice }: {
    brackets: Bracket[]
    targets?: Target[]
    stopPrice?: number | null
  },
) {
  return (
    <div className='pt-1 pb-[5px] text-xs space-y-1.5'>
      <div className='text-muted-foreground'>Brackets:</div>
      {brackets.map((b, i) => {
        // tp_rank is 1-based; the targets[] list is 0-indexed.
        const tp = targets?.[b.tp_rank - 1]
        const tpPrice = tp?.price
        const derivedState = b.derived_state ?? 'pending'
        return (
          <div key={b.id} className='space-y-0.5'>
            <div className='flex items-center gap-2'>
              <span className='text-muted-foreground w-6 shrink-0'>#{i + 1}</span>
              <span className='text-muted-foreground'>{b.quantity}×</span>
              <span className='flex items-center gap-1'>
                <span className='text-red-500'>SL</span>
                <span className='font-medium'>
                  {stopPrice != null ? `$${formatPrice(stopPrice)}` : '—'}
                </span>
                <span className='text-muted-foreground font-mono'>
                  {b.ibkr_stop_order_id ? `#${b.ibkr_stop_order_id}` : '—'}
                </span>
              </span>
              <span className='flex items-center gap-1'>
                <span className='text-green-600'>TP</span>
                <span className='font-medium'>
                  {tpPrice != null ? `$${formatPrice(tpPrice)}` : '—'}
                </span>
                <span className='text-muted-foreground font-mono'>
                  {b.ibkr_tp_order_id ? `#${b.ibkr_tp_order_id}` : '—'}
                </span>
              </span>
            </div>
            <div className='pl-6'>
              <span
                className={cn(
                  'inline-block px-1.5 py-0.5 rounded border text-[10px] font-medium whitespace-nowrap',
                  bracketStateColor(derivedState),
                )}
                title='Derived from keryx_orders + ibkr_orders'
              >
                {formatBracketState(derivedState)}
              </span>
            </div>
          </div>
        )
      })}
    </div>
  )
}

// Check if trade has partial close data
function hasPartialCloses(position: Position): boolean {
  const hasPartialExits = (position.partial_exits?.length ?? 0) > 0
  const hasMultipleExits = (position.exits?.length ?? 0) > 1
  const hasRemainingDiff = position.initial_quantity !== undefined
    && position.remaining_quantity !== undefined
    && position.initial_quantity !== position.remaining_quantity
  return hasPartialExits || hasMultipleExits || hasRemainingDiff
}

// Format points with sign (points calculated by API)
function formatPoints(points: number | null | undefined): string {
  if (points == null) return '+0.00 pts'
  const sign = points >= 0 ? '+' : ''
  return `${sign}${points.toFixed(2)} pts`
}

interface PositionCardProps {
  position: Position
  onClose?: () => void
  isClosed?: boolean
  isCarriedOver?: boolean
  isPending?: boolean
  onCancelPending?: () => void
  onEditPending?: (position: Position) => void
  /** Trading date (YYYY-MM-DD) for the session being viewed. Used to show date prefix on cross-day trades. */
  tradingDate?: string
}

function formatDuration(startTime: string, endTime?: string): string {
  const start = new Date(startTime)
  const end = endTime ? new Date(endTime) : new Date()
  const diffMs = end.getTime() - start.getTime()

  const hours = Math.floor(diffMs / (1000 * 60 * 60))
  const minutes = Math.floor((diffMs % (1000 * 60 * 60)) / (1000 * 60))
  const seconds = Math.floor((diffMs % (1000 * 60)) / 1000)

  if (hours > 0) {
    return `${hours}h ${minutes}m`
  }
  if (minutes > 0) {
    return `${minutes}m`
  }
  // For very short trades, show seconds or "< 1m"
  if (seconds > 0) {
    return `${seconds}s`
  }
  return '< 1s'
}

function formatTime(timestamp: string, referenceTimestamp?: string, forceDate?: boolean): string {
  const date = new Date(timestamp)
  const time = date.toLocaleTimeString('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })

  const showDate = forceDate || (referenceTimestamp
    && date.toDateString() !== new Date(referenceTimestamp).toDateString())

  if (showDate) {
    const month = (date.getMonth() + 1).toString().padStart(2, '0')
    const day = date.getDate().toString().padStart(2, '0')
    return `${month}/${day} ${time}`
  }
  return time
}

/** Format a VWAP level update timestamp as HH:MM in ET */
function formatLevelUpdateTime(isoTimestamp: string): string {
  return new Date(isoTimestamp).toLocaleTimeString('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    timeZone: 'America/New_York',
  })
}

export function PositionCard({
  position,
  onClose,
  isClosed = false,
  isCarriedOver = false,
  isPending = false,
  onCancelPending,
  onEditPending,
  tradingDate,
}: PositionCardProps) {
  const [showCloseConfirm, setShowCloseConfirm] = useState(false)
  const [closing, setClosing] = useState(false)
  const [showPriceEditor, setShowPriceEditor] = useState(false)
  const [priceEditorMode, setPriceEditorMode] = useState<'target' | 'stop'>('target')
  const [repriceSlotIndex, setRepriceSlotIndex] = useState<number | null>(null)
  const [showLogs, setShowLogs] = useState(false)
  const [showCancelConfirm, setShowCancelConfirm] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [showApproveConfirm, setShowApproveConfirm] = useState(false)
  const [approving, setApproving] = useState(false)

  const direction = position.direction
  const isFvgrev = position.trade_alert?.source === 'FVGREV'
  const zoneTvid = isFvgrev ? position.trade_alert?.zone_tvid ?? null : null
  // Post-migration 145: status enum collapsed; 'expired' and 'invalidated' fold into 'cancelled'.
  const isCancelledPending = isPending && position.status === 'cancelled'
  const isApprovalRequired = isPending && position.status === 'pending_approval'
  const duration = isClosed ? formatDuration(position.opened_at, position.closed_at) : null
  // Show date prefix when trade's calendar date (in PT) differs from the trading date
  const ptDateStr = (ts: string) =>
    new Date(ts).toLocaleDateString('en-US', { timeZone: 'America/Los_Angeles' })
  const needsDatePrefix = tradingDate
    ? ptDateStr(position.opened_at) !== ptDateStr(tradingDate + 'T12:00:00')
      || !!(position.closed_at
        && ptDateStr(position.closed_at) !== ptDateStr(tradingDate + 'T12:00:00'))
    : false
  const forceDate = isCarriedOver || needsDatePrefix
  const entryTime = formatTime(
    position.opened_at,
    forceDate ? undefined : (position.closed_at ?? undefined),
    forceDate,
  )
  const exitTime = position.closed_at
    ? formatTime(position.closed_at, forceDate ? undefined : position.opened_at, forceDate)
    : null

  const remainingQty = position.remaining_quantity ?? position.initial_quantity
  const [closeQuantity, setCloseQuantity] = useState(remainingQty)

  const canEditExits = !isClosed && !isPending
  const openEditTargets = () => {
    setPriceEditorMode('target')
    setRepriceSlotIndex(null)
    setShowPriceEditor(true)
  }
  // Per-bracket TP repricing: edit one slot's price, qty locked by the bracket.
  const openRepriceTarget = (slotIdx: number) => {
    setPriceEditorMode('target')
    setRepriceSlotIndex(slotIdx)
    setShowPriceEditor(true)
  }
  const openEditStop = () => {
    setPriceEditorMode('stop')
    setRepriceSlotIndex(null)
    setShowPriceEditor(true)
  }
  // Unified TP list = broker fills (truth) + still-working targets. A filled
  // slot appears as a fill row (with broker price); a slot that hasn't filled
  // appears as a pending target. `status` is already broker-truth-resolved
  // server-side (_resolve_target_status), so a stale JSONB "pending" can't
  // double-show a slot that actually filled. Remainder is display-only — drop it.
  const exitFills = isClosed ? (position.exits ?? []) : (position.partial_exits ?? [])
  const pendingTargets = isClosed
    ? []
    : (position.targets ?? []).filter(
      (t) =>
        t.quantity > 0
        && t.level.name !== 'remainder'
        && t.status !== 'filled'
        && t.status !== 'cancelled',
    )
  const exitSectionHeader = exitFills.length > 0
    ? `${position.initial_quantity} contract${
      position.initial_quantity === 1 ? '' : 's'
    }, ${exitFills.length} ${exitFills.length === 1 ? 'exit' : 'exits'} (fill price)`
    : 'Take profit'
  const showExitSection = exitFills.length > 0 || pendingTargets.length > 0 || canEditExits
  const showStopLine = position.stop?.price != null || canEditExits

  const handleClose = async () => {
    setClosing(true)
    try {
      const qty = closeQuantity < remainingQty ? closeQuantity : undefined
      await api.closeTrade(position.id, qty)
      onClose?.()
    } catch (error) {
      console.error('Failed to close trade:', error)
    } finally {
      setClosing(false)
    }
  }

  const handleCancelPending = async () => {
    setCancelling(true)
    try {
      await api.cancelPendingOrder(position.id)
      onCancelPending?.()
    } catch (error) {
      console.error('Failed to cancel order:', error)
    } finally {
      setCancelling(false)
    }
  }

  const handleApprove = async () => {
    setApproving(true)
    try {
      await api.approvePendingApprovalTrade(position.id)
      onCancelPending?.() // reuse refresh callback — same parent invalidation
    } catch (error) {
      console.error('Failed to approve trade:', error)
    } finally {
      setApproving(false)
    }
  }

  const isClosing = position.status === 'closing'
  const borderColor = isPending
    ? (isCancelledPending
      ? 'rgba(115, 115, 115, 0.3)'
      : isApprovalRequired
      ? 'rgba(239, 68, 68, 0.7)' // red dashed for approval-required
      : 'rgba(234, 179, 8, 0.5)')
    : isClosing
    ? '#f59e0b'
    : direction === 'long'
    ? '#22c55e'
    : '#ef4444'

  return (
    <Card
      style={{ border: `2px ${isPending ? 'dashed' : 'solid'} ${borderColor}` }}
      className={cn(
        'relative',
        isPending && !isCancelledPending && !isApprovalRequired && 'bg-yellow-500/5',
        isApprovalRequired && 'bg-red-500/5',
        isCancelledPending && 'bg-muted/50 opacity-75',
      )}
    >
      <CardHeader className='flex flex-row items-start justify-between space-y-0 pb-2'>
        <div className='flex flex-col gap-1'>
          <CardTitle className='text-sm font-medium flex items-center gap-2'>
            {isPending && !isCancelledPending && (
              isApprovalRequired
                ? (
                  <span
                    className='inline-flex items-center gap-1 text-red-500 font-semibold'
                    title='Approval required — alert fired during the profile approval window'
                  >
                    <AlertTriangle className='h-3.5 w-3.5' />
                    PENDING (AR)
                  </span>
                )
                : <span className='text-yellow-500'>PENDING</span>
            )}
            {position.contract_ticker
              ? (
                <span className='text-xs px-1.5 py-0.5 rounded bg-slate-700 text-slate-200 font-semibold'>
                  {position.contract_ticker}
                </span>
              )
              : <span>{position.ticker}</span>}
            {/* Show position fraction for trades with partial exits, otherwise just quantity */}
            {!isPending && hasPartialCloses(position) && !isClosed
              ? (
                <span className='text-muted-foreground'>
                  {position.remaining_quantity ?? position.initial_quantity}/{position
                    .initial_quantity}
                </span>
              )
              : (
                <span className='text-muted-foreground'>
                  ×{position.initial_quantity}
                </span>
              )}
            <span className={direction === 'long' ? 'text-green-500' : 'text-red-500'}>
              {direction === 'long' ? 'LONG' : 'SHORT'}
            </span>
            {!isPending && (
              <span className='text-muted-foreground'>
                @ ${formatPrice(position.entry_price)}
              </span>
            )}
          </CardTitle>
          <div className='text-xs text-muted-foreground'>
            {isPending
              ? `Created ${entryTime}`
              : isClosed
              ? `${entryTime}${exitTime ? ` - ${exitTime}` : ''} • ${duration}`
              : `${entryTime} • ${formatDuration(position.opened_at)}`}
          </div>
          <div className='flex items-center gap-2'>
            <div className='flex items-center gap-1.5'>
              <div
                className='text-[10px] text-muted-foreground/60 cursor-pointer hover:text-muted-foreground transition-colors'
                onClick={(e) => {
                  e.stopPropagation()
                  navigator.clipboard.writeText(position.id)
                }}
                title='Click to copy ID'
              >
                ID: {position.id.substring(0, 8)}
              </div>
              <span title='View trade logs'>
                <FileText
                  size={11}
                  className='text-muted-foreground/40 cursor-pointer hover:text-muted-foreground transition-colors'
                  onClick={(e) => {
                    e.stopPropagation()
                    setShowLogs(true)
                  }}
                />
              </span>
            </div>
            {position.trade_alert?.tvid && position.trade_alert.tvid !== '000000'
              && ['FVGREV', 'PWR', 'PIN'].includes(
                position.trade_alert?.source ?? '',
              ) && (
              <div className='flex items-center gap-2'>
                <div
                  className='text-[10px] text-muted-foreground/60 cursor-pointer hover:text-muted-foreground transition-colors'
                  onClick={(e) => {
                    e.stopPropagation()
                    navigator.clipboard.writeText(position.trade_alert!.tvid)
                  }}
                  title='Click to copy Alert TVID'
                >
                  Alert TVID: {position.trade_alert.tvid}
                </div>
                {zoneTvid && zoneTvid !== '000000' && (
                  <div
                    className='text-[10px] text-muted-foreground/60 cursor-pointer hover:text-muted-foreground transition-colors'
                    onClick={(e) => {
                      e.stopPropagation()
                      navigator.clipboard.writeText(zoneTvid)
                    }}
                    title='Click to copy Zone TVID'
                  >
                    Zone TVID: {zoneTvid}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
        <div className='flex flex-col items-end gap-1'>
          {isCancelledPending && (
            <Badge className={cn('text-xs', 'bg-red-600 text-white')}>CANCELLED</Badge>
          )}
          <div className='flex items-center gap-2'>
            {isCarriedOver && (
              <span
                className='text-xs px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-400 border border-blue-500/20 font-semibold'
                title='Trade was open at RTH close'
              >
                CO
              </span>
            )}
            {isClosing && (
              <span
                className='text-xs px-2 py-0.5 rounded-full bg-amber-500/10 text-amber-400 border border-amber-500/20 font-semibold flex items-center gap-1'
                title='Awaiting fill confirmation from IBKR'
              >
                <AlertTriangle className='h-3 w-3' />
                CLOSING
              </span>
            )}
            {position.trade_alert?.source
              ? (() => {
                const badge = getAlertTypeBadgeClasses(position.trade_alert.source, direction)
                return (
                  <span
                    className={cn(
                      'inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium border',
                      badge.bgColor,
                      badge.textColor,
                      badge.borderColor,
                    )}
                  >
                    {badge.icon}
                    <span className='ml-1'>{badge.label}</span>
                  </span>
                )
              })()
              : (
                <span className='inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium bg-slate-500/20 text-slate-400 border border-slate-500/30'>
                  Manual
                </span>
              )}
          </div>
        </div>
      </CardHeader>
      <CardContent>
        <div className='space-y-3'>
          {/* Pending: show limit price row */}
          {isPending && (
            <div className='flex justify-between items-center'>
              <span className='text-sm text-muted-foreground'>
                {isApprovalRequired
                  ? 'Proposed Limit (awaiting approval)'
                  : `Limit Order${position.limit_price_from_ibkr ? ' (from IBKR)' : ''}`}
              </span>
              <span
                className={cn(
                  'text-lg font-bold',
                  isCancelledPending
                    ? 'text-muted-foreground'
                    : isApprovalRequired
                    ? 'text-red-500'
                    : 'text-yellow-500',
                )}
              >
                {formatPrice(position.limit_price)}
              </span>
            </div>
          )}

          {/* P&L — hidden for pending orders */}
          {!isPending && (
            <div className='flex items-baseline justify-between'>
              <div className='flex flex-col'>
                <span className='text-2xl font-bold'>
                  <PnLDisplay value={position.pnl_dollars} type='currency' />
                </span>
                {!isClosed && (
                  <PriceAge
                    timestamp={position.price_updated_at}
                    staleThreshold={90}
                    className='mt-0.5'
                  />
                )}
              </div>
              <span className='text-sm text-muted-foreground'>
                <span className={position.pnl_dollars >= 0 ? 'text-green-500' : 'text-red-500'}>
                  {isClosed && (position.exits?.length ?? 0) >= 2 ? 'Avg ' : ''}
                  {formatPoints(position.points)}
                </span>
              </span>
            </div>
          )}

          {/* Peak & Drawdown — hidden for pending orders */}
          {!isPending && (
            <div className='flex items-center justify-between text-xs border-t pt-2'>
              <div className='flex items-center gap-1'>
                <span className='text-muted-foreground'>Peak:</span>
                <span className='font-medium text-green-500'>
                  {`${(position.peak_pnl_pts ?? 0).toFixed(1)} pts`}
                </span>
              </div>
              <div className='flex items-center gap-1'>
                <span className='text-muted-foreground'>Drawdown:</span>
                <span className='font-medium text-red-500'>
                  {`${(position.max_drawdown_pts ?? 0).toFixed(1)} pts`}
                </span>
              </div>
            </div>
          )}

          {
            /* Unified take-profit list: broker fills (truth) + still-working
              targets. Replaces the former duplicative Partial-Exits / exits +
              Targets blocks. A filled slot shows as a fill row (broker price +
              "filled"); a slot that hasn't filled shows as a pending target
              (gray targeted points + inline Edit). `status` is broker-truth-
              resolved server-side, so a stale JSONB "pending" can't double-show
              a slot that actually filled. */
          }
          {showExitSection && (
            <div className='border-t pt-2 space-y-1'>
              <div className='text-xs text-muted-foreground mb-1'>{exitSectionHeader}</div>
              {exitFills.map((exit: PartialExit) => (
                <ExitRow
                  key={`fill-${exit.sequence}`}
                  exit={exit}
                  isClosed={isClosed}
                  showFilledBadge
                />
              ))}
              {pendingTargets.map((target: Target, idx: number) => (
                <PendingTargetRow
                  key={`tp-${idx}`}
                  target={target}
                  onEdit={canEditExits ? () => openRepriceTarget(idx) : undefined}
                />
              ))}
              {exitFills.length === 0 && pendingTargets.length === 0 && canEditExits && (
                <div className='flex items-center justify-between text-xs'>
                  <span className='text-muted-foreground/60'>No target set</span>
                  <EditButton onClick={openEditTargets} title='Edit targets' />
                </div>
              )}
              {!isClosed && position.realized_pnl_dollars != null && (
                <div className='mt-2 pt-2 border-t border-dashed text-xs space-y-1'>
                  <div className='flex justify-between'>
                    <span className='text-muted-foreground'>Realized:</span>
                    <span
                      className={position.realized_pnl_dollars >= 0
                        ? 'text-green-500/80'
                        : 'text-red-500/80'}
                    >
                      {position.realized_pnl_dollars >= 0 ? '+' : ''}${position.realized_pnl_dollars
                        .toFixed(2)}
                    </span>
                  </div>
                  <div className='flex justify-between'>
                    <span className='text-muted-foreground'>Unrealized:</span>
                    <span
                      className={(position.pnl_dollars - position.realized_pnl_dollars) >= 0
                        ? 'text-green-500'
                        : 'text-red-500'}
                    >
                      {(position.pnl_dollars - position.realized_pnl_dollars) >= 0
                        ? '+'
                        : ''}${(position.pnl_dollars - position.realized_pnl_dollars).toFixed(2)}
                    </span>
                  </div>
                </div>
              )}
            </div>
          )}

          {showStopLine && (
            <CompactStop
              position={position}
              direction={direction}
              onEdit={canEditExits ? openEditStop : undefined}
            />
          )}

          {
            /* Per-slot IBKR brackets (parallel-native-brackets, Chunk 7).
              Shown for any position the API returned brackets for — open trades
              and pending LMTs both have rows in keryx_brackets once submitted. */
          }
          {!isClosed && position.brackets && position.brackets.length > 0 && (
            <BracketRows
              brackets={position.brackets}
              targets={position.targets}
              stopPrice={position.stop?.price ?? null}
            />
          )}

          {isPending && !isCancelledPending && (
            <div className='pt-2 flex gap-2'>
              {isApprovalRequired && (
                <Button
                  variant='default'
                  size='sm'
                  className='flex-1 bg-red-600 hover:bg-red-700 text-white'
                  onClick={() => setShowApproveConfirm(true)}
                >
                  <AlertTriangle className='w-3 h-3 mr-1' />
                  Approve
                </Button>
              )}
              <Button
                variant='outline'
                size='sm'
                className='flex-1'
                onClick={() => onEditPending?.(position)}
              >
                <Pencil className='w-3 h-3 mr-1' />
                Edit
              </Button>
              <Button
                variant='outline'
                size='sm'
                className='flex-1 text-red-500 border-red-500/30 hover:bg-red-500/10'
                onClick={() => setShowCancelConfirm(true)}
              >
                Cancel
              </Button>
            </div>
          )}

          {/* Approve confirmation dialog */}
          {isApprovalRequired && (
            <Dialog open={showApproveConfirm} onOpenChange={setShowApproveConfirm}>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>Approve {direction} {position.ticker} Limit Order?</DialogTitle>
                  <DialogDescription>
                    This will submit a {direction} {position.initial_quantity}× {position.ticker}
                    {' '}
                    LMT order to IBKR at{' '}
                    <span className='font-bold'>${formatPrice(position.limit_price)}</span>.
                    {position.stop?.price && (
                      <>
                        {' '}Stop loss:{' '}
                        <span className='font-bold'>
                          ${formatPrice(position.stop.price)}
                        </span>.
                      </>
                    )}
                  </DialogDescription>
                </DialogHeader>
                <DialogFooter>
                  <Button
                    variant='outline'
                    onClick={() =>
                      setShowApproveConfirm(false)}
                    disabled={approving}
                  >
                    Keep Pending
                  </Button>
                  <Button
                    variant='default'
                    className='bg-red-600 hover:bg-red-700 text-white'
                    onClick={async () => {
                      await handleApprove()
                      setShowApproveConfirm(false)
                    }}
                    disabled={approving}
                  >
                    {approving ? 'Approving…' : 'Approve & Submit'}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          )}

          {
            /* Cancel pending confirm dialog. When any bracket is at
             * bracket_state='open' the IBKR parent has actually filled —
             * cancelling will market-close the position, not just void a
             * queued LMT. Swap copy to surface that risk. */
          }
          {isPending && (() => {
            const hasOpenBracket = (position.brackets ?? []).some(
              (b) => b.derived_state === 'open',
            )
            return (
              <Dialog open={showCancelConfirm} onOpenChange={setShowCancelConfirm}>
                <DialogContent>
                  <DialogHeader>
                    <DialogTitle>
                      {hasOpenBracket ? 'Cancel Will Close Open Position' : 'Cancel Pending Order'}
                    </DialogTitle>
                    <DialogDescription>
                      {hasOpenBracket
                        ? (
                          <>
                            This trade has open IBKR brackets. Cancelling will market-close the
                            position. Proceed only if you intend to flatten this {direction}{' '}
                            {position.ticker} position now.
                          </>
                        )
                        : (
                          <>
                            Are you sure you want to cancel this {direction} limit order at{' '}
                            {formatPrice(position.limit_price)}?
                          </>
                        )}
                    </DialogDescription>
                  </DialogHeader>
                  <DialogFooter>
                    <Button
                      variant='outline'
                      onClick={() => setShowCancelConfirm(false)}
                      disabled={cancelling}
                    >
                      Keep Order
                    </Button>
                    <Button
                      variant='destructive'
                      onClick={async () => {
                        await handleCancelPending()
                        setShowCancelConfirm(false)
                      }}
                      disabled={cancelling}
                    >
                      {cancelling
                        ? (hasOpenBracket ? 'Closing...' : 'Cancelling...')
                        : (hasOpenBracket ? 'Market-Close Position' : 'Cancel Order')}
                    </Button>
                  </DialogFooter>
                </DialogContent>
              </Dialog>
            )
          })()}

          {!isClosed && !isPending && onClose && (
            <>
              <Button
                variant='destructive'
                size='sm'
                className='w-full'
                onClick={() => {
                  setCloseQuantity(remainingQty)
                  setShowCloseConfirm(true)
                }}
              >
                Close Position
              </Button>

              <Dialog open={showCloseConfirm} onOpenChange={setShowCloseConfirm}>
                <DialogContent>
                  <DialogHeader>
                    <DialogTitle>Close Position</DialogTitle>
                    <DialogDescription>
                      {position.ticker} {direction === 'long' ? 'LONG' : 'SHORT'} — {remainingQty}
                      {' '}
                      contract{remainingQty !== 1 ? 's' : ''} remaining
                    </DialogDescription>
                  </DialogHeader>
                  {remainingQty > 1 && (
                    <div className='flex items-center gap-3 py-2'>
                      <label className='text-sm text-muted-foreground whitespace-nowrap'>
                        Close:
                      </label>
                      <div className='flex items-center gap-2 flex-1'>
                        <Button
                          variant='outline'
                          size='sm'
                          className='h-8 w-8 p-0'
                          onClick={() => setCloseQuantity(q => Math.max(1, q - 1))}
                          disabled={closeQuantity <= 1}
                        >
                          −
                        </Button>
                        <input
                          type='number'
                          min={1}
                          max={remainingQty}
                          value={closeQuantity}
                          onChange={e =>
                            setCloseQuantity(
                              Math.max(1, Math.min(remainingQty, Number(e.target.value) || 1)),
                            )}
                          className='h-8 w-16 rounded-md border bg-background px-2 text-center text-sm [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none'
                        />
                        <Button
                          variant='outline'
                          size='sm'
                          className='h-8 w-8 p-0'
                          onClick={() => setCloseQuantity(q => Math.min(remainingQty, q + 1))}
                          disabled={closeQuantity >= remainingQty}
                        >
                          +
                        </Button>
                      </div>
                      <Button
                        variant='ghost'
                        size='sm'
                        className='text-xs'
                        onClick={() => setCloseQuantity(remainingQty)}
                      >
                        All
                      </Button>
                    </div>
                  )}
                  <DialogFooter>
                    <Button
                      variant='outline'
                      onClick={() => setShowCloseConfirm(false)}
                      disabled={closing}
                    >
                      Keep Open
                    </Button>
                    <Button
                      variant='destructive'
                      onClick={async () => {
                        await handleClose()
                        setShowCloseConfirm(false)
                      }}
                      disabled={closing}
                    >
                      {closing
                        ? 'Processing...'
                        : closeQuantity < remainingQty
                        ? `Close ${closeQuantity} of ${remainingQty}`
                        : 'Close All'}
                    </Button>
                  </DialogFooter>
                </DialogContent>
              </Dialog>
            </>
          )}

          {!isClosed && !isPending && (
            <PriceTargetEditor
              isOpen={showPriceEditor}
              onClose={() => {
                setShowPriceEditor(false)
                setRepriceSlotIndex(null)
              }}
              tradeId={position.id}
              ticker={position.ticker}
              currentPrice={position.current_price || position.entry_price}
              direction={direction}
              currentTarget={position.price_profit_target}
              currentStop={position.stop?.price}
              initialMode={priceEditorMode}
              entryPrice={position.entry_price}
              remainingQuantity={position.remaining_quantity ?? position.initial_quantity}
              initialQuantity={position.initial_quantity}
              onUpdate={() => onClose?.()}
              repriceSlotIndex={repriceSlotIndex ?? undefined}
              initialTargets={pendingTargets.map(t => ({
                points: t.points,
                quantity: t.quantity,
                level: t.level.name,
                price: t.price,
              }))}
            />
          )}
        </div>
      </CardContent>

      <TradeLogsDialog
        isOpen={showLogs}
        onClose={() => setShowLogs(false)}
        tradeId={position.id}
        ticker={position.ticker}
        direction={direction}
        quantity={position.initial_quantity}
        entryPrice={position.entry_price}
        pnlDollars={isClosed ? position.pnl_dollars : undefined}
      />
    </Card>
  )
}
