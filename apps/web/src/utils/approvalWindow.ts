import type { DirectionalBias, DirectionPolicy, TimeWindow } from '@/types/profile'

/**
 * True when `nowHHMM` (the current PT minute as "HH:MM") falls inside the
 * given approval window. Both bounds are inclusive.
 *
 * Returns false when the window is null/undefined, disabled, missing
 * start/end, or when `nowHHMM` is outside the window.
 *
 * This mirrors the backend `utils.time.is_inside_window` semantics so the
 * banner and the gate flip in lockstep on each minute boundary. A wrapping
 * window (start > end, e.g. 15:00 -> 13:00) spans midnight. Lexicographic
 * compare is valid because both bounds are zero-padded "HH:MM".
 */
export function isInsideApprovalWindow(
  window: TimeWindow | null | undefined,
  nowHHMM: string,
): boolean {
  if (!window) return false
  if (window.enabled === false) return false
  if (!window.start || !window.end) return false
  if (window.start <= window.end) {
    return nowHHMM >= window.start && nowHHMM <= window.end
  }
  return nowHHMM >= window.start || nowHHMM <= window.end
}

/**
 * Effective gating status for one direction, right now. Mirrors the
 * precedence in `alert_subscriber`: a bias `block` skips outright, a bias
 * `approval` always needs approval, and an `auto` (or bias-off) side needs
 * approval only while inside the time-boxed approval window.
 */
export type SideStatus = 'auto' | 'approval' | 'block'

export interface GateBannerState {
  show: boolean
  long: SideStatus
  short: SideStatus
  headline: string
  detail: string
  /** "HH:MM" suffix, set only when the gate is purely window-driven (no bias policy active). */
  untilEnd: string | null
  /** 'block' when either side is blocked → deeper-red treatment. */
  severity: 'approval' | 'block'
}

function sideStatus(policy: DirectionPolicy, inWindow: boolean): SideStatus {
  if (policy === 'block') return 'block'
  if (policy === 'approval') return 'approval'
  return inWindow ? 'approval' : 'auto'
}

function headlineFor(long: SideStatus, short: SideStatus): string {
  const key = `${long}|${short}`
  switch (key) {
    case 'approval|approval':
      return 'Trade Approval Required — Longs & Shorts'
    case 'approval|auto':
      return 'Long Trade Approval Required'
    case 'auto|approval':
      return 'Short Trade Approval Required'
    case 'block|block':
      return 'Trading Blocked — Longs & Shorts'
    case 'block|auto':
      return 'Longs Blocked'
    case 'auto|block':
      return 'Shorts Blocked'
    case 'block|approval':
      return 'Longs Blocked · Short Approval Required'
    case 'approval|block':
      return 'Shorts Blocked · Long Approval Required'
    default:
      return ''
  }
}

function sideCause(
  label: string,
  policy: DirectionPolicy,
  status: SideStatus,
  window: TimeWindow | null | undefined,
): string {
  if (status === 'auto') return `${label}: trading automatically.`
  if (status === 'block') return `${label}: blocked by directional bias.`
  if (policy === 'approval') return `${label}: approval required (directional bias).`
  const range = window?.start && window?.end ? ` ${window.start}–${window.end}` : ''
  return `${label}: approval required (inside the${range} approval window).`
}

/**
 * Compute the Dashboard gate banner from the active profile's approval window
 * + directional bias and the current PT minute. Pure function so the banner
 * stays in lockstep with the backend gate and is unit-testable.
 */
export function computeGateBanner(
  window: TimeWindow | null | undefined,
  bias: DirectionalBias | null | undefined,
  nowHHMM: string,
): GateBannerState {
  const inWindow = isInsideApprovalWindow(window, nowHHMM)
  const biasOn = !!bias?.enabled
  const longPolicy: DirectionPolicy = biasOn ? (bias?.long ?? 'auto') : 'auto'
  const shortPolicy: DirectionPolicy = biasOn ? (bias?.short ?? 'auto') : 'auto'

  const long = sideStatus(longPolicy, inWindow)
  const short = sideStatus(shortPolicy, inWindow)

  const show = long !== 'auto' || short !== 'auto'
  const severity: 'approval' | 'block' = long === 'block' || short === 'block'
    ? 'block'
    : 'approval'

  const biasDrivesGate = longPolicy !== 'auto' || shortPolicy !== 'auto'
  const untilEnd = inWindow && !biasDrivesGate && window?.end ? window.end : null

  const detail = !show
    ? ''
    : [
      sideCause('Longs', longPolicy, long, window),
      sideCause('Shorts', shortPolicy, short, window),
    ].join(' ')

  return { show, long, short, headline: headlineFor(long, short), detail, untilEnd, severity }
}

// Cached at module scope — `Intl.DateTimeFormat` allocation is expensive and
// the Dashboard banner ticks every 30s + re-derives `inApprovalWindow` on
// every render. Mirrors the pattern in `tradingDate.ts`.
const _PT_HHMM = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/Los_Angeles',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

/**
 * Format the current Date as "HH:MM" in PT. Default helper used by the
 * Dashboard banner; tests pass an explicit minute via `nowHHMM`.
 */
export function nowHHMMInPT(now: Date = new Date()): string {
  return _PT_HHMM.format(now)
}
