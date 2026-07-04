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
  SPX_0DTE_REV_CROSS: { textColor: 'text-cyan-500', icon: '⚡', label: 'SPX 0DTE Cross' },
  SPX_0DTE_REV_DIV: { textColor: 'text-teal-500', icon: '↗️', label: 'SPX 0DTE Div' },
  // Single generic "noteworthy candle" heads-up from noteworthy-candles.pine. The
  // formation type rides in the payload (SUBTYPE|DIR|LABEL); AlertCard pulls the
  // spoken LABEL out of the message body to show alongside this badge.
  NWC: { textColor: 'text-emerald-500', icon: '💥', label: 'NWC' },
  HTFPVTSWP: { textColor: 'text-purple-500', icon: '🧹', label: 'HTFPVTSWP' },
  VMVTREG: { textColor: 'text-orange-500', icon: '🚦', label: 'VMVTREG' },
  LRCTAG: { textColor: 'text-indigo-500', icon: '📐', label: 'LRCTAG' },
  EMATAG: { textColor: 'text-lime-500', icon: '📈', label: 'EMATAG' },
  // trend-regime-change.pine — companion (TTS/push only, never trades). Icon is
  // direction-driven in getAlertTypeBadgeClasses: 🐂 bullish / 🐻 bearish. The
  // 🔄 here is the fallback when direction is absent.
  TRC: { textColor: 'text-sky-500', icon: '🔄', label: 'TRC' },
  // wyckoff-spring-upthrust.pine — companion (TTS/push only, never trades).
  // Icon is direction-driven in getAlertTypeBadgeClasses: ⬆️ spring (long) /
  // ⬇️ upthrust (short). The ⬆️ here is the fallback when direction is absent.
  WYCKSWP: { textColor: 'text-fuchsia-500', icon: '⬆️', label: 'WYCKSWP' },
  // quasimodo.pine — companion (TTS/push only, never trades). Icon is
  // direction-driven in getAlertTypeBadgeClasses: ↗️ long / ↘️ short. The ↗️
  // here is the fallback when direction is absent.
  QM: { textColor: 'text-amber-500', icon: '↗️', label: 'QM' },
  // pivot-tracker.pine successive-pivot runs — companion (TTS/push only, never
  // trades). Two sources, one per pattern (direction is fixed per source, so the
  // icon lives here, not in getAlertTypeBadgeClasses): 3HL = higher-lows base
  // (bullish), 3LH = lower-highs base (bearish).
  '3HL': { textColor: 'text-green-400', icon: '📈', label: '3HL' },
  '3LH': { textColor: 'text-red-400', icon: '📉', label: '3LH' },
  // pivot-tracker.pine "h"-pattern reversal — companion (TTS/push only, never
  // trades). Single source; the payload LABEL distinguishes "possible" vs
  // confirmed. Direction tint (bullish h / bearish inverted h) comes from the bg.
  HREV: { textColor: 'text-teal-400', icon: '🪝', label: 'HREV' },
  // Native confluence engine — advisory only (never trades). The badge label is
  // made dynamic ("CONF {grade}") in AlertCard from the alert grade; this is the
  // base label/icon. Direction tint comes from the bg as with the other sources.
  CONF: { textColor: 'text-violet-500', icon: '🧩', label: 'CONF' },
  // Native scenario detector — Prior-RTH Failed Breakout (advisory only, never
  // trades). Direction tint (bull-trap short / bear-trap long) comes from the bg.
  PRTHFB: { textColor: 'text-yellow-500', icon: '📉', label: 'Failed Breakout' },
}

const FALLBACK: AlertTypeInfo = { textColor: 'text-slate-400', icon: '📢', label: '' }

/** Check if a source is an SPX 0DTE reversal variant (cross or divergence). */
export function isSPX0DTESource(source: string | null | undefined): boolean {
  const upper = source?.toUpperCase() ?? ''
  return upper === 'SPX_0DTE_REV_CROSS' || upper === 'SPX_0DTE_REV_DIV'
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

  // WYCKSWP/QM read as matched directional pairs driven by direction (not
  // subtype): WYCKSWP ⬆️/⬇️, QM ↗️/↘️ — distinct glyphs so the two companion
  // reversal sources are visually separable.
  const icon = upperSource === 'WYCKSWP'
    ? (isLong ? '⬆️' : '⬇️')
    : upperSource === 'QM'
    ? (isLong ? '↗️' : '↘️')
    : upperSource === 'TRC'
    ? (isLong ? '🐂' : '🐻')
    : info.icon

  return {
    bgColor: isNeutral ? 'bg-slate-500/20' : isLong ? 'bg-green-500/20' : 'bg-red-500/20',
    textColor: info.textColor,
    borderColor: isNeutral
      ? 'border-slate-500/30'
      : isLong
      ? 'border-green-500'
      : 'border-red-500',
    icon,
    label: info.label || (source ?? 'Alert'),
  }
}

export function getAlertTypeColor(source: string | null | undefined): string {
  const info = source ? ALERT_TYPE_MAP[source.toUpperCase()] : null
  return info?.textColor ?? FALLBACK.textColor
}
