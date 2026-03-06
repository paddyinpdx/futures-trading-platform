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
    manual: 'Manual',
    direction_change: 'Direction Change',
    scale_out: 'Scale Out',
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
  // Legacy format support (pre-migration data)
  if (reason.startsWith('key_level_tp:')) {
    const level = reason.slice('key_level_tp:'.length)
    if (LEVEL_DISPLAY_NAMES[level]) return LEVEL_DISPLAY_NAMES[level]
    return level.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase())
  }
  if (reason === 'remainder_tp') return 'Remainder TP'
  return reason.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase())
}

/**
 * Get text color class for exit reason (used in Dashboard inline display)
 */
export function getExitReasonColor(reason: string): string {
  // Colors match the Exit Settings section on the Trading Profiles page
  const colors: Record<string, string> = {
    target: 'text-green-600',
    stop_loss: 'text-red-600',
    tighter_stop: 'text-amber-600',
    remainder_tp: 'text-green-600',
    ema_exit: 'text-cyan-600',
    lost_ema: 'text-cyan-600',
    eod_close: 'text-muted-foreground',
    direction_change: 'text-sky-500',
    manual: 'text-muted-foreground',
    scale_out: 'text-green-600',
  }
  return colors[reason]
    || (reason.startsWith('tp:') || reason.startsWith('key_level_tp:')
      ? 'text-green-600'
      : 'text-muted-foreground')
}

/**
 * Get badge color classes for exit reason (used in Backtest badges)
 */
export function getExitReasonBadgeColor(reason: string): string {
  // Colors match the Exit Settings section on the Trading Profiles page
  const colors: Record<string, string> = {
    target: 'border-green-600 text-green-600',
    stop_loss: 'border-red-600 text-red-600',
    tighter_stop: 'border-amber-600 text-amber-600',
    remainder_tp: 'border-green-600 text-green-600',
    ema_exit: 'border-cyan-600 text-cyan-600',
    lost_ema: 'border-cyan-600 text-cyan-600',
    eod_close: 'border-gray-500 text-gray-500',
    direction_change: 'border-sky-500 text-sky-500',
    manual: 'border-gray-500 text-gray-500',
    scale_out: 'border-green-600 text-green-600',
  }
  return colors[reason]
    || (reason.startsWith('tp:') || reason.startsWith('key_level_tp:')
      ? 'border-green-600 text-green-600'
      : 'border-muted-foreground text-muted-foreground')
}
