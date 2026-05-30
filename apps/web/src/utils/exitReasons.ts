/**
 * Shared utilities for formatting and styling exit reasons.
 * Used by both Backtest results and Dashboard views.
 */

import { formatLevelDisplayName, toTitleCase } from '@/lib/utils'

export function formatExitReason(reason: string): string {
  if (!reason) return 'Manual'

  const labels: Record<string, string> = {
    target: 'Take Profit',
    stop_loss: 'Stop Loss',
    tighten_on_in_profit: 'Tighten on In-Profit',
    tighten_on_tp: 'Tighten on TP',
    pre_on_flat: 'Pre-ON Flat',
    friday_flat: 'Friday Flat',
    close_eod_due_to_margin_reqts: 'EOD Margin Trim',
    manual: 'Manual',
    manual_ibkr_app: 'Manual (from IBKR)',
    direction_change: 'Direction Change',
    rev_direction_change: 'Direction Change',
    fvgrev_direction_change: 'Direction Change',
    mac_direction_change: 'Direction Change',
    bbrev_direction_change: 'Direction Change',
    stale_trade_be: 'Stale Trade Breakeven',
    partial_close: 'Partial Close',
  }
  if (labels[reason]) return labels[reason]
  if (reason.startsWith('tp:') || reason.startsWith('sl:')) {
    // TP fills carry a parenthesised offset suffix:
    //   "tp:D8EMA (+0.00)" → "Daily 8 EMA (+0.00)"
    //   "tp:custom (-12.50)" → "Custom TP (-12.50)"
    // Strip the suffix so formatLevelDisplayName only operates on the
    // level name (and its LEVEL_DISPLAY_NAMES lookup), then re-append.
    const body = reason.slice(3)
    const match = body.match(/^(.*?)(\s\([+-][0-9.]+\))$/)
    const levelName = match ? match[1] : body
    const suffix = match ? match[2] : ''
    // Fixed two-target TP slots render as "Fixed TP" — the points distance
    // is not encoded in the level name and the slot identity (tp1 vs tp2)
    // is bookkeeping that doesn't matter for the display.
    if (levelName === 'fixed_tp1' || levelName === 'fixed_tp2') {
      return `Fixed TP${suffix}`
    }
    return `${formatLevelDisplayName(levelName)}${suffix}`
  }
  return toTitleCase(reason)
}

// Full Tailwind classes — dynamic construction (e.g. `text-${color}`) gets purged.
const EXIT_REASON_TEXT: Record<string, string> = {
  target: 'text-green-600',
  stop_loss: 'text-red-600',
  tighten_on_in_profit: 'text-amber-600',
  tighten_on_tp: 'text-amber-600',
  pre_on_flat: 'text-gray-500',
  friday_flat: 'text-gray-500',
  close_eod_due_to_margin_reqts: 'text-amber-600',
  direction_change: 'text-sky-500',
  rev_direction_change: 'text-sky-500',
  fvgrev_direction_change: 'text-sky-500',
  mac_direction_change: 'text-sky-500',
  bbrev_direction_change: 'text-sky-500',
  stale_trade_be: 'text-amber-600',
  manual: 'text-gray-500',
  manual_ibkr_app: 'text-gray-500',
  partial_close: 'text-green-600',
}

const EXIT_REASON_BADGE: Record<string, string> = {
  target: 'border-green-600 text-green-600',
  stop_loss: 'border-red-600 text-red-600',
  tighten_on_in_profit: 'border-amber-600 text-amber-600',
  tighten_on_tp: 'border-amber-600 text-amber-600',
  pre_on_flat: 'border-gray-500 text-gray-500',
  friday_flat: 'border-gray-500 text-gray-500',
  close_eod_due_to_margin_reqts: 'border-amber-600 text-amber-600',
  direction_change: 'border-sky-500 text-sky-500',
  rev_direction_change: 'border-sky-500 text-sky-500',
  fvgrev_direction_change: 'border-sky-500 text-sky-500',
  mac_direction_change: 'border-sky-500 text-sky-500',
  bbrev_direction_change: 'border-sky-500 text-sky-500',
  stale_trade_be: 'border-amber-600 text-amber-600',
  manual: 'border-gray-500 text-gray-500',
  manual_ibkr_app: 'border-gray-500 text-gray-500',
  partial_close: 'border-green-600 text-green-600',
}

const TP_TEXT = 'text-green-600'
const TP_BADGE = 'border-green-600 text-green-600'
const SL_TEXT = 'text-red-600'
const SL_BADGE = 'border-red-600 text-red-600'
const FALLBACK_TEXT = 'text-muted-foreground'
const FALLBACK_BADGE = 'border-muted-foreground text-muted-foreground'

function resolvePrefixedText(reason: string): string {
  if (reason.startsWith('tp:')) return TP_TEXT
  if (reason.startsWith('sl:')) return SL_TEXT
  return FALLBACK_TEXT
}

function resolvePrefixedBadge(reason: string): string {
  if (reason.startsWith('tp:')) return TP_BADGE
  if (reason.startsWith('sl:')) return SL_BADGE
  return FALLBACK_BADGE
}

/**
 * Get text color class for exit reason (used in Dashboard inline display)
 */
export function getExitReasonColor(reason: string): string {
  return EXIT_REASON_TEXT[reason] || resolvePrefixedText(reason)
}

/**
 * Get badge color classes for exit reason (used in Backtest badges)
 */
export function getExitReasonBadgeColor(reason: string): string {
  return EXIT_REASON_BADGE[reason] || resolvePrefixedBadge(reason)
}
