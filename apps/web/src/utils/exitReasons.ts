/**
 * Shared utilities for formatting and styling exit reasons.
 * Used by both Backtest results and Dashboard views.
 */

const ACRONYMS = new Set(['rth', 'ema', 'vwap', 'fvg', 'hls', 'ma', 'poc', 'vah', 'val'])

function titleWithAcronyms(text: string): string {
  return text
    .replace(/_/g, ' ')
    .split(' ')
    .map(w => (ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w[0].toUpperCase() + w.slice(1)))
    .join(' ')
}

export function formatExitReason(reason: string): string {
  if (!reason) return 'Manual'

  const labels: Record<string, string> = {
    target: 'Take Profit',
    stop_loss: 'Stop Loss',
    breakeven: 'BE Stop',
    breakeven_exit: 'BE Stop',
    trailing_stop: 'Trailing Stop',
    ema_exit: 'Lost EMA',
    lost_ema: 'Lost EMA',
    eod_close: 'EOD Close',
    manual: 'Manual',
    direction_change: 'Direction Change',
    // Scale-out exit reasons
    target_1: 'Target 1',
    target_2: 'Target 2',
    target_3: 'Target 3',
    runner_be_exit: 'Runner BE Stop',
    scale_out: 'Scale Out',
  }
  if (labels[reason]) return labels[reason]
  if (reason.startsWith('key_level_tp:')) {
    const level = reason.slice('key_level_tp:'.length)
    if (level.startsWith('fvg_')) {
      // fvg_supply_bottom → "KL TP: Supply Zone Bottom"
      const parts = level.slice(4).split('_')
      const dir = parts[0] ? parts[0][0].toUpperCase() + parts[0].slice(1) : 'FVG'
      const edge = parts[1] ? parts[1][0].toUpperCase() + parts[1].slice(1) : ''
      return `KL TP: ${dir} Zone ${edge}`.trim()
    }
    return `KL TP: ${titleWithAcronyms(level)}`
  }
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
    breakeven: 'text-amber-600',
    breakeven_exit: 'text-amber-600',
    trailing_stop: 'text-purple-600',
    ema_exit: 'text-cyan-600',
    lost_ema: 'text-cyan-600',
    eod_close: 'text-muted-foreground',
    direction_change: 'text-sky-500',
    manual: 'text-muted-foreground',
    // Scale-out exit reasons
    target_1: 'text-green-600',
    target_2: 'text-green-600',
    target_3: 'text-green-600',
    runner_be_exit: 'text-amber-600',
    scale_out: 'text-green-600',
  }
  return colors[reason]
    || (reason.startsWith('key_level_tp:') ? 'text-green-600' : 'text-muted-foreground')
}

/**
 * Get badge color classes for exit reason (used in Backtest badges)
 */
export function getExitReasonBadgeColor(reason: string): string {
  // Colors match the Exit Settings section on the Trading Profiles page
  const colors: Record<string, string> = {
    target: 'border-green-600 text-green-600',
    stop_loss: 'border-red-600 text-red-600',
    breakeven: 'border-amber-600 text-amber-600',
    breakeven_exit: 'border-amber-600 text-amber-600',
    trailing_stop: 'border-purple-600 text-purple-600',
    ema_exit: 'border-cyan-600 text-cyan-600',
    lost_ema: 'border-cyan-600 text-cyan-600',
    eod_close: 'border-gray-500 text-gray-500',
    direction_change: 'border-sky-500 text-sky-500',
    manual: 'border-gray-500 text-gray-500',
    // Scale-out exit reasons
    target_1: 'border-green-600 text-green-600',
    target_2: 'border-green-600 text-green-600',
    target_3: 'border-green-600 text-green-600',
    runner_be_exit: 'border-amber-600 text-amber-600',
    scale_out: 'border-green-600 text-green-600',
  }
  return colors[reason]
    || (reason.startsWith('key_level_tp:')
      ? 'border-green-600 text-green-600'
      : 'border-muted-foreground text-muted-foreground')
}
