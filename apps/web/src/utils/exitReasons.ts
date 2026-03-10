/**
 * Shared utilities for formatting and styling exit reasons.
 * Used by both Backtest results and Dashboard views.
 */

import { LEVEL_DISPLAY_NAMES } from '@/lib/utils'

export function formatExitReason(reason: string): string {
  if (!reason) return 'Manual'

  const labels: Record<string, string> = {
    target: 'Take Profit',
    stop_loss: 'Stop Loss',
    tighter_stop: 'Tighter Stop',
    ema_exit: 'Lost EMA',
    lost_ema: 'Lost EMA',
    eod_close: 'EOD Close',
    close_eod_due_to_margin_reqts: 'EOD Margin Trim',
    manual: 'Manual',
    direction_change: 'Direction Change',
    partial_close: 'Partial Close',
  }
  if (labels[reason]) return labels[reason]
  if (reason.startsWith('tp:')) {
    const level = reason.slice('tp:'.length)
    if (level === 'custom') return 'Custom TP'
    if (level === 'remainder') return 'Remainder TP'
    if (LEVEL_DISPLAY_NAMES[level]) return LEVEL_DISPLAY_NAMES[level]
    if (level.startsWith('fvg_')) {
      // fvg_supply_bottom_6050.25 → "Supply Zone Bottom"
      const parts = level.slice(4).split('_')
      const dir = parts[0] ? parts[0][0].toUpperCase() + parts[0].slice(1) : 'FVG'
      const edge = parts[1] ? parts[1][0].toUpperCase() + parts[1].slice(1) : ''
      return `${dir} Zone ${edge}`.trim()
    }
    return level.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase())
  }
  return reason.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase())
}

const EXIT_REASON_COLORS: Record<string, string> = {
  target: 'green-600',
  stop_loss: 'red-600',
  tighter_stop: 'amber-600',
  ema_exit: 'cyan-600',
  lost_ema: 'cyan-600',
  eod_close: 'gray-500',
  close_eod_due_to_margin_reqts: 'amber-600',
  direction_change: 'sky-500',
  manual: 'gray-500',
  partial_close: 'green-600',
}

function _resolveColor(reason: string, fallback: string): string {
  return EXIT_REASON_COLORS[reason]
    || (reason.startsWith('tp:') ? 'green-600' : fallback)
}

/**
 * Get text color class for exit reason (used in Dashboard inline display)
 */
export function getExitReasonColor(reason: string): string {
  return `text-${_resolveColor(reason, 'muted-foreground')}`
}

/**
 * Get badge color classes for exit reason (used in Backtest badges)
 */
export function getExitReasonBadgeColor(reason: string): string {
  const color = _resolveColor(reason, 'muted-foreground')
  return `border-${color} text-${color}`
}
