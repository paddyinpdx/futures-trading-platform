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
  MAC: { textColor: 'text-amber-500', icon: '⚡', label: 'MAC' },
  ORB: { textColor: 'text-cyan-500', icon: '💥', label: 'ORB' },
  HLS: { textColor: 'text-sky-500', icon: '📍', label: 'HLS' },
  FVGREV: { textColor: 'text-rose-500', icon: '🔷', label: 'FVGREV' },
  FVGMO: { textColor: 'text-orange-500', icon: '🔶', label: 'FVGMO' },
}

const FALLBACK: AlertTypeInfo = { textColor: 'text-slate-400', icon: '📢', label: '' }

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
  const info = (source ? ALERT_TYPE_MAP[source.toUpperCase()] : null) ?? FALLBACK
  const isLong = direction === 'long' || direction === 'bullish'

  return {
    bgColor: isLong ? 'bg-green-500/20' : 'bg-red-500/20',
    textColor: info.textColor,
    borderColor: isLong ? 'border-green-500/30' : 'border-red-500/30',
    icon: info.icon,
    label: info.label || (source ?? 'Alert'),
  }
}

export function getAlertTypeColor(source: string | null | undefined): string {
  const info = source ? ALERT_TYPE_MAP[source.toUpperCase()] : null
  return info?.textColor ?? FALLBACK.textColor
}
