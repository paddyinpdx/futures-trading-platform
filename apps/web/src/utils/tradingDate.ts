/**
 * Trading-date helpers — mirrors the API's session model.
 *
 * The futures session boundary is 15:00 PT (Pacific Time): each "trading
 * date" runs from prev-day 15:00 PT to today 15:00 PT. Weekends are not
 * trading dates — Sunday's Globex session opens at 15:00 PT and belongs
 * to Monday's trading date in `session_range_utc(Monday)`.
 *
 * Anywhere the UI sends `globalDate` to the backend, it should be a
 * trading date produced by these helpers, not a calendar date.
 */

// Reuse the same Intl.DateTimeFormat for every call — `getTradingDate` runs
// in render hot paths (Dashboard, GlobalDatePicker), and Intl objects are
// expensive to allocate.
const PT_FORMATTER = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/Los_Angeles',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  hourCycle: 'h23',
})

/** Now in PT, returned as a YYYY-MM-DD calendar date + 24h hour. DST-safe. */
export function nowPT(): { date: string; hour: number } {
  const parts = Object.fromEntries(
    PT_FORMATTER.formatToParts(new Date()).map(p => [p.type, p.value]),
  )
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    hour: parseInt(parts.hour, 10),
  }
}

/** Add `days` to a YYYY-MM-DD string. Noon-anchored to dodge DST shifts. */
export function addDays(dateStr: string, days: number): string {
  const d = new Date(`${dateStr}T12:00:00`)
  d.setDate(d.getDate() + days)
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${dd}`
}

/** True if dateStr (YYYY-MM-DD) lands on Saturday or Sunday. */
export function isWeekend(dateStr: string): boolean {
  const dow = new Date(`${dateStr}T12:00:00`).getDay()
  return dow === 0 || dow === 6
}

/** Snap forward to the next Mon-Fri. Returns dateStr unchanged if already a weekday. */
export function snapForwardToWeekday(dateStr: string): string {
  let d = dateStr
  while (isWeekend(d)) d = addDays(d, 1)
  return d
}

/** Snap backward to the previous Mon-Fri. Returns dateStr unchanged if already a weekday. */
export function snapBackwardToWeekday(dateStr: string): string {
  let d = dateStr
  while (isWeekend(d)) d = addDays(d, -1)
  return d
}

/**
 * Today's trading date in PT.
 * - Before 15:00 PT: today's calendar date.
 * - After 15:00 PT: tomorrow's calendar date (next session has begun).
 * - Weekend result: snapped forward to Monday.
 */
export function getTradingDate(): string {
  const { date, hour } = nowPT()
  const advanced = hour >= 15 ? addDays(date, 1) : date
  return snapForwardToWeekday(advanced)
}
