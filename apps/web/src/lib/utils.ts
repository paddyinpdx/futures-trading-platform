import { type ClassValue, clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function formatCurrency(value: number | null | undefined): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value ?? 0)
}

export function formatPercent(value: number | null | undefined): string {
  const v = value ?? 0
  const sign = v >= 0 ? '+' : ''
  return `${sign}${v.toFixed(2)}%`
}

export function formatPrice(value: number | null | undefined): string {
  return (value ?? 0).toFixed(2)
}

/** Convert snake_case to Title Case (e.g. "max_contracts_reached" → "Max Contracts Reached") */
const ACRONYMS = new Set([
  'rth',
  'ema',
  'vwap',
  'fvg',
  'fvgrev',
  'hls',
  'ma',
  'mac',
  'poc',
  'tp',
  'sma',
])

export function toTitleCase(s: string): string {
  return s.replace(/_/g, ' ').split(' ').map((w) => {
    return ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1)
  }).join(' ')
}

export const LEVEL_DISPLAY_NAMES: Record<string, string> = {
  // KDL (Key Daily Levels)
  prior_rth_high: 'Prior RTH High',
  prior_rth_low: 'Prior RTH Low',
  settlement: 'Settlement',
  on_high: 'Overnight High',
  on_low: 'Overnight Low',
  prior_halfback: 'Prior Halfback',
  prior_close: 'Prior Close',
  prior_rth_close: 'Prior RTH Close',
  gap_fill: 'Gap Fill',
  // VPL (Volume Profile Levels)
  vah: 'Value Area High',
  poc: 'Point of Control',
  val: 'Value Area Low',
  // RVW (Rolling VWAPs)
  rvw_m: 'Monthly VWAP',
  rvw_q: 'Quarterly VWAP',
  rvw_y: 'Yearly VWAP',
  rvw_d: 'Daily VWAP',
  rvw_w: 'Weekly VWAP',
  // MA (Daily Moving Averages)
  D8EMA: 'Daily 8 EMA',
  D21EMA: 'Daily 21 EMA',
  D50SMA: 'Daily 50 SMA',
  D200SMA: 'Daily 200 SMA',
  // 2DVW
  '2dvw': '2-Day VWAP',
  // Intraday MAs
  '5m8EMA': '5m 8 EMA',
  '5m21EMA': '5m 21 EMA',
  // Take profit targets
  custom: 'Custom TP',
  remainder: 'Remainder TP',
  // Stop labels
  stale_trade_be: 'Stale Trade BE',
}

/** Extract 6-digit TVID from a pipe-delimited TradingView alert message. */
export function extractTvid(tvAlertMessage: string | null): string {
  if (!tvAlertMessage) return '000000'
  const parts = tvAlertMessage.split('|')
  if (parts.length >= 2 && /^\d{6}$/.test(parts[1])) return parts[1]
  return '000000'
}

/** Short-period VWAP levels that update every 5-min bar (show timestamps on UI) */
export const SHORT_PERIOD_VWAP_LEVELS = new Set(['rvw_d', '2dvw'])

/** Format FVG level name: "fvg_supply_bottom" → "Supply Zone Bottom" */
export function formatFvgLevelName(name: string): string {
  const parts = name.slice(4).split('_') // ["supply","bottom"] or ["demand","top"]
  const dir = parts[0] ? parts[0][0].toUpperCase() + parts[0].slice(1) : 'FVG'
  const edge = parts[1] ? parts[1][0].toUpperCase() + parts[1].slice(1) : ''
  return `${dir} Zone ${edge}`.trim()
}

/** Format a level key to its display name, using LEVEL_DISPLAY_NAMES lookup, FVG parsing, or title case fallback. */
export function formatLevelDisplayName(level: string): string {
  if (level.startsWith('xt:')) {
    return formatLevelDisplayName(level.slice(3)) + ' (MES)'
  }
  if (LEVEL_DISPLAY_NAMES[level]) return LEVEL_DISPLAY_NAMES[level]
  if (level.startsWith('fvg_')) return formatFvgLevelName(level)
  return toTitleCase(level)
}

/**
 * Format a date string for display in page titles.
 * Returns "Today" for current date, otherwise "Jan 25, 2026" format.
 */
export function formatDateForTitle(dateStr: string): string {
  const today = new Date()
  const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${
    String(today.getDate()).padStart(2, '0')
  }`
  if (dateStr === todayStr) return 'Today'
  // Add time to avoid timezone issues when parsing date-only strings
  const date = new Date(dateStr + 'T12:00:00')
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}
