/**
 * Shared alert type color/icon map for trade alert sources.
 * Single source of truth used by AlertCard (Alerts page) and Dashboard views.
 */

interface AlertTypeInfo {
  textColor: string
  icon: string
  label: string
}

export const ALERT_TYPE_MAP: Record<string, AlertTypeInfo> = {
  REV: { textColor: 'text-violet-500', icon: '🔃', label: 'REV' },
  REVM: { textColor: 'text-fuchsia-500', icon: '🔃', label: 'REVM' },
  FVGREV: { textColor: 'text-rose-500', icon: '🔷', label: 'FVGREV' },
  MAC: { textColor: 'text-blue-500', icon: '📊', label: 'MAC' },
  BBREV_CROSS: { textColor: 'text-amber-500', icon: '🪃', label: 'BBREV_CROSS' },
  BBREV_C60: { textColor: 'text-amber-500', icon: '🪃', label: 'BBREV_CROSS' },
  BBREV_CROSS_SPX: { textColor: 'text-cyan-500', icon: '⚡', label: 'BBREV_CROSS_SPX' },
  BBREV_DIV_SPX: { textColor: 'text-teal-500', icon: '↗️', label: 'BBREV_DIV_SPX' },
  PWR: { textColor: 'text-emerald-500', icon: '💥', label: 'PWR' },
  PIN: { textColor: 'text-yellow-500', icon: '📍', label: 'PIN' },
  VREV: { textColor: 'text-sky-500', icon: '🔁', label: 'VREV' },
  RCLM: { textColor: 'text-indigo-500', icon: '🔄', label: 'RCLM' },
}

const FALLBACK: AlertTypeInfo = { textColor: 'text-slate-400', icon: '📢', label: '' }

/** Check if a source is any BBREV variant. */
export function isBBREVSource(source: string | null | undefined): boolean {
  const upper = source?.toUpperCase() ?? ''
  return upper === 'BBREV_CROSS' || upper === 'BBREV_CROSS_SPX' || upper === 'BBREV_DIV_SPX'
}

interface AlertTypeBadgeClasses {
  bgColor: string
  textColor: string
  borderColor: string
  icon: string
  label: string
}

export function getAlertTypeBadgeClasses(
  source: string | null | undefined,
  direction: string | null | undefined,
): AlertTypeBadgeClasses {
  const upperSource = source?.toUpperCase() ?? ''
  const info = (upperSource ? ALERT_TYPE_MAP[upperSource] : null) ?? FALLBACK
  const isLong = direction === 'long' || direction === 'bullish'

  // MAC uses direction-specific icons: golden cross (long) vs death cross (short)
  const icon = source?.toUpperCase() === 'MAC'
    ? (isLong ? '✨' : '💀')
    : info.icon

  return {
    bgColor: isLong ? 'bg-green-500/20' : 'bg-red-500/20',
    textColor: info.textColor,
    borderColor: isLong ? 'border-green-500/30' : 'border-red-500/30',
    icon,
    label: info.label || (source ?? 'Alert'),
  }
}

export function getAlertTypeColor(source: string | null | undefined): string {
  const info = source ? ALERT_TYPE_MAP[source.toUpperCase()] : null
  return info?.textColor ?? FALLBACK.textColor
}
