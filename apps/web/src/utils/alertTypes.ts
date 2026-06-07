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
  FVGREV: { textColor: 'text-rose-500', icon: '🔷', label: 'FVGREV' },
  FVGCBO: { textColor: 'text-orange-500', icon: '🚀', label: 'FVGCBO' },
  BBREV_CROSS_SPX: { textColor: 'text-cyan-500', icon: '⚡', label: 'BBREV_CROSS_SPX' },
  BBREV_DIV_SPX: { textColor: 'text-teal-500', icon: '↗️', label: 'BBREV_DIV_SPX' },
  PWR: { textColor: 'text-emerald-500', icon: '💥', label: 'PWR' },
  PIN: { textColor: 'text-yellow-500', icon: '📍', label: 'PIN' },
  VREV: { textColor: 'text-sky-500', icon: '🔁', label: 'VREV' },
  E: { textColor: 'text-amber-500', icon: '🫂', label: 'Engulfing' },
  VIX_SMT: { textColor: 'text-orange-500', icon: '🚨', label: 'VIX_SMT' },
  POCHVNTAG: { textColor: 'text-amber-500', icon: '🎯', label: 'POCHVNTAG' },
  HTFPVTSWP: { textColor: 'text-purple-500', icon: '🧹', label: 'HTFPVTSWP' },
  VMVTREV: { textColor: 'text-yellow-500', icon: '⭐', label: 'VMVTREV' },
  VMVTREG: { textColor: 'text-orange-500', icon: '🚦', label: 'VMVTREG' },
  // U-Turn (multi-TF). Magnet icon — default orientation (curve on bottom)
  // for bullish; vertically flipped to ∩ for bearish (see AlertCard).
  U5: { textColor: 'text-purple-500', icon: '🧲', label: 'U5' },
  U15: { textColor: 'text-purple-500', icon: '🧲', label: 'U15' },
  U30: { textColor: 'text-purple-500', icon: '🧲', label: 'U30' },
  SMCREV: { textColor: 'text-pink-500', icon: '💔', label: 'SMCREV' },
  LRCTAG: { textColor: 'text-indigo-500', icon: '📐', label: 'LRCTAG' },
}

const FALLBACK: AlertTypeInfo = { textColor: 'text-slate-400', icon: '📢', label: '' }

/** Check if a source is any BBREV variant. */
export function isBBREVSource(source: string | null | undefined): boolean {
  const upper = source?.toUpperCase() ?? ''
  return upper === 'BBREV_CROSS_SPX' || upper === 'BBREV_DIV_SPX'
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
  const isNeutral = direction === 'neutral'

  return {
    bgColor: isNeutral ? 'bg-slate-500/20' : isLong ? 'bg-green-500/20' : 'bg-red-500/20',
    textColor: info.textColor,
    borderColor: isNeutral
      ? 'border-slate-500/30'
      : isLong
      ? 'border-green-500'
      : 'border-red-500',
    icon: info.icon,
    label: info.label || (source ?? 'Alert'),
  }
}

export function getAlertTypeColor(source: string | null | undefined): string {
  const info = source ? ALERT_TYPE_MAP[source.toUpperCase()] : null
  return info?.textColor ?? FALLBACK.textColor
}
