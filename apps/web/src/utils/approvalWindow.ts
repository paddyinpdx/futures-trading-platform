import type { TimeWindow } from '@/types/profile'

/**
 * True when `nowHHMM` (the current PT minute as "HH:MM") falls inside the
 * given approval window. Both bounds are inclusive.
 *
 * Returns false when the window is null/undefined, disabled, missing
 * start/end, or when `nowHHMM` is outside the window.
 *
 * This mirrors the backend `utils.time.is_inside_window` semantics so the
 * banner and the gate flip in lockstep on each minute boundary.
 */
export function isInsideApprovalWindow(
  window: TimeWindow | null | undefined,
  nowHHMM: string,
): boolean {
  if (!window) return false
  if (window.enabled === false) return false
  if (!window.start || !window.end) return false
  return nowHHMM >= window.start && nowHHMM <= window.end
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
