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

/**
 * The status PLUS what's driving it — needed to annotate each side. A
 * window-driven approval is time-boxed ("Until 0900"); a bias-driven approval
 * (or block) is always-on ("All Times"). Bias dominates the window: a side
 * set to bias `approval` needs approval after the window ends too.
 */
type SideDriver = 'auto' | 'approval-window' | 'approval-bias' | 'block'

export interface GateBannerState {
  show: boolean
  long: SideStatus
  short: SideStatus
  headline: string
  detail: string
  /** 'block' when either side is blocked → deeper-red treatment. */
  severity: 'approval' | 'block'
}

function sideDriver(policy: DirectionPolicy, inWindow: boolean): SideDriver {
  if (policy === 'block') return 'block'
  if (policy === 'approval') return 'approval-bias'
  return inWindow ? 'approval-window' : 'auto'
}

function driverToStatus(driver: SideDriver): SideStatus {
  if (driver === 'block') return 'block'
  if (driver === 'auto') return 'auto'
  return 'approval'
}

function fmtEnd(end: string | null | undefined): string {
  return end ? end.replace(':', '') : ''
}

interface GatedSide {
  name: string
  driver: SideDriver
}

function buildHeadline(sides: GatedSide[], end: string): string {
  if (sides.length === 0) return ''

  const hasBlock = sides.some((s) => s.driver === 'block')
  const hasApproval = sides.some((s) => s.driver.startsWith('approval'))

  if (hasBlock && !hasApproval) {
    return `Trading Blocked — ${sides.map((s) => s.name).join(' & ')}`
  }

  if (hasApproval && !hasBlock) {
    const timing = (d: SideDriver) => (d === 'approval-window' ? `Until ${end}` : 'All Times')
    if (sides.length === 2 && timing(sides[0].driver) === timing(sides[1].driver)) {
      return `Trade Approval Required — ${sides[0].name} & ${sides[1].name} (${
        timing(sides[0].driver)
      })`
    }
    return `Trade Approval Required — ${
      sides.map((s) => `${s.name} (${timing(s.driver)})`).join(' & ')
    }`
  }

  const annotate = (d: SideDriver) =>
    d === 'block'
      ? 'Blocked'
      : d === 'approval-window'
      ? `Approval Until ${end}`
      : 'Approval All Times'
  return `Trade Gating Active — ${
    sides.map((s) => `${s.name} (${annotate(s.driver)})`).join(' & ')
  }`
}

function sideCause(
  label: string,
  driver: SideDriver,
  window: TimeWindow | null | undefined,
): string {
  if (driver === 'auto') return `${label}: trading automatically.`
  if (driver === 'block') return `${label}: blocked by directional bias.`
  if (driver === 'approval-bias') {
    return `${label}: approval required (directional bias, all times).`
  }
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

  const longDriver = sideDriver(longPolicy, inWindow)
  const shortDriver = sideDriver(shortPolicy, inWindow)
  const long = driverToStatus(longDriver)
  const short = driverToStatus(shortDriver)

  const sides: GatedSide[] = []
  if (longDriver !== 'auto') sides.push({ name: 'Longs', driver: longDriver })
  if (shortDriver !== 'auto') sides.push({ name: 'Shorts', driver: shortDriver })

  const show = sides.length > 0
  const severity: 'approval' | 'block' = long === 'block' || short === 'block'
    ? 'block'
    : 'approval'

  const detail = !show
    ? ''
    : [
      sideCause('Longs', longDriver, window),
      sideCause('Shorts', shortDriver, window),
    ].join(' ')

  return {
    show,
    long,
    short,
    headline: buildHeadline(sides, fmtEnd(window?.end)),
    detail,
    severity,
  }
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
