/**
 * Shared utilities for formatting and styling exit reasons.
 * Used by both Backtest results and Dashboard views.
 */

export function formatExitReason(reason: string): string {
  if (!reason) return 'Manual'

  const labels: Record<string, string> = {
    target: 'Take Profit',
    stop_loss: 'Stop Loss',
    breakeven: 'Breakeven Exit',
    breakeven_exit: 'Breakeven Exit', // Legacy: historical trades may use this reason
    trailing_stop: 'Trailing Stop',
    ema_exit: 'EMA Exit',
    lost_ema: 'Lost 5m 8 EMA',
    eod_close: 'EOD Close',
    manual: 'Manual',
    direction_change: 'Direction Change',
    // Scale-out exit reasons
    target_1: 'Target 1',
    target_2: 'Target 2',
    target_3: 'Target 3',
    runner_be_exit: 'Runner BE Exit',
    scale_out: 'Scale Out',
  }
  return labels[reason] || reason.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase())
}

/**
 * Get text color class for exit reason (used in Dashboard inline display)
 */
export function getExitReasonColor(reason: string): string {
  const colors: Record<string, string> = {
    target: 'text-green-500',
    stop_loss: 'text-red-500',
    breakeven: 'text-blue-500',
    breakeven_exit: 'text-blue-500',
    trailing_stop: 'text-yellow-500',
    ema_exit: 'text-orange-500',
    eod_close: 'text-muted-foreground',
    direction_change: 'text-muted-foreground',
    manual: 'text-muted-foreground',
    // Scale-out exit reasons
    target_1: 'text-green-500',
    target_2: 'text-green-500',
    target_3: 'text-green-500',
    runner_be_exit: 'text-blue-500',
    scale_out: 'text-green-500',
  }
  return colors[reason] || 'text-muted-foreground'
}

/**
 * Get badge color classes for exit reason (used in Backtest badges)
 */
export function getExitReasonBadgeColor(reason: string): string {
  const colors: Record<string, string> = {
    target: 'border-green-500 text-green-500',
    stop_loss: 'border-red-500 text-red-500',
    breakeven: 'border-blue-500 text-blue-500',
    breakeven_exit: 'border-blue-500 text-blue-500',
    trailing_stop: 'border-yellow-500 text-yellow-500',
    ema_exit: 'border-orange-500 text-orange-500',
    eod_close: 'border-gray-500 text-gray-500',
    direction_change: 'border-gray-500 text-gray-500',
    manual: 'border-gray-500 text-gray-500',
    // Scale-out exit reasons
    target_1: 'border-green-500 text-green-500',
    target_2: 'border-green-500 text-green-500',
    target_3: 'border-green-500 text-green-500',
    runner_be_exit: 'border-blue-500 text-blue-500',
    scale_out: 'border-green-500 text-green-500',
  }
  return colors[reason] || 'border-muted-foreground text-muted-foreground'
}
