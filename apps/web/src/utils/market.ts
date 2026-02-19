/** Futures session: Sunday 15:00 PT – Friday 15:00 PT */
export function isFuturesSession(): boolean {
  const now = new Date()
  const fmt = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Los_Angeles',
    weekday: 'short',
    hour: 'numeric',
    hour12: false,
  })
  const parts = fmt.formatToParts(now)
  const weekday = parts.find(p => p.type === 'weekday')!.value
  const hour = Number(parts.find(p => p.type === 'hour')!.value)
  const dayMap: Record<string, number> = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 }
  const day = dayMap[weekday]
  // Sun after 15:00, Mon–Thu all day, Fri before 15:00
  return (day === 0 && hour >= 15)
    || (day >= 1 && day <= 4)
    || (day === 5 && hour < 15)
}
