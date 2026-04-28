import {
  addDays,
  getTradingDate,
  isWeekend,
  nowPT,
  snapBackwardToWeekday,
  snapForwardToWeekday,
} from '@/utils/tradingDate'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

/** Build a UTC instant equivalent to a given PT wall-clock time.
 *  Used with vi.setSystemTime to simulate "now" in PT regardless of the
 *  test runner's local timezone. */
function ptInstant(year: number, month: number, day: number, hour: number, minute = 0): Date {
  // PT is UTC-8 (PST) or UTC-7 (PDT). For these test dates we hardcode the
  // offset that applies; tests below pick dates with unambiguous offsets.
  // Everything from late-March through early-November is PDT (UTC-7).
  const isPDT = (() => {
    if (month >= 4 && month <= 10) return true
    if (month === 3 && day >= 9) return true // approximate; tests use safe dates
    if (month === 11 && day < 2) return true
    return false
  })()
  const offsetHours = isPDT ? 7 : 8
  return new Date(Date.UTC(year, month - 1, day, hour + offsetHours, minute))
}

describe('tradingDate', () => {
  describe('addDays', () => {
    it('adds positive days', () => {
      expect(addDays('2026-04-27', 1)).toBe('2026-04-28')
      expect(addDays('2026-04-27', 5)).toBe('2026-05-02')
    })

    it('subtracts with negative days', () => {
      expect(addDays('2026-04-27', -1)).toBe('2026-04-26')
      expect(addDays('2026-04-01', -1)).toBe('2026-03-31')
    })

    it('crosses year boundary', () => {
      expect(addDays('2026-12-31', 1)).toBe('2027-01-01')
      expect(addDays('2026-01-01', -1)).toBe('2025-12-31')
    })

    it('survives DST spring-forward day (US: 2026-03-08)', () => {
      // The day clocks jump from 02:00 → 03:00. Noon-anchored Date construction
      // means we never sit on the gap, so day arithmetic stays correct.
      expect(addDays('2026-03-07', 1)).toBe('2026-03-08')
      expect(addDays('2026-03-08', 1)).toBe('2026-03-09')
    })

    it('survives DST fall-back day (US: 2026-11-01)', () => {
      // The day clocks jump from 02:00 → 01:00. Same noon-anchored guarantee.
      expect(addDays('2026-10-31', 1)).toBe('2026-11-01')
      expect(addDays('2026-11-01', 1)).toBe('2026-11-02')
    })
  })

  describe('isWeekend', () => {
    it('Saturday is weekend', () => {
      expect(isWeekend('2026-04-25')).toBe(true) // Saturday
    })

    it('Sunday is weekend', () => {
      expect(isWeekend('2026-04-26')).toBe(true) // Sunday
    })

    it('Mon-Fri are not weekend', () => {
      expect(isWeekend('2026-04-27')).toBe(false) // Monday
      expect(isWeekend('2026-04-28')).toBe(false) // Tuesday
      expect(isWeekend('2026-04-29')).toBe(false) // Wednesday
      expect(isWeekend('2026-04-30')).toBe(false) // Thursday
      expect(isWeekend('2026-05-01')).toBe(false) // Friday
    })
  })

  describe('snapForwardToWeekday', () => {
    it('Saturday → Monday', () => {
      expect(snapForwardToWeekday('2026-04-25')).toBe('2026-04-27')
    })

    it('Sunday → Monday', () => {
      expect(snapForwardToWeekday('2026-04-26')).toBe('2026-04-27')
    })

    it('weekday returned unchanged', () => {
      expect(snapForwardToWeekday('2026-04-27')).toBe('2026-04-27') // Mon
      expect(snapForwardToWeekday('2026-05-01')).toBe('2026-05-01') // Fri
    })
  })

  describe('snapBackwardToWeekday', () => {
    it('Saturday → Friday', () => {
      expect(snapBackwardToWeekday('2026-04-25')).toBe('2026-04-24')
    })

    it('Sunday → Friday', () => {
      expect(snapBackwardToWeekday('2026-04-26')).toBe('2026-04-24')
    })

    it('weekday returned unchanged', () => {
      expect(snapBackwardToWeekday('2026-04-27')).toBe('2026-04-27')
    })
  })

  describe('nowPT', () => {
    beforeEach(() => {
      vi.useFakeTimers()
    })
    afterEach(() => {
      vi.useRealTimers()
    })

    it('reports PT date and hour at 14:59 PT (before session boundary)', () => {
      vi.setSystemTime(ptInstant(2026, 4, 27, 14, 59)) // Mon 14:59 PT (PDT)
      const { date, hour } = nowPT()
      expect(date).toBe('2026-04-27')
      expect(hour).toBe(14)
    })

    it('reports PT date and hour at 15:00 PT (session boundary)', () => {
      vi.setSystemTime(ptInstant(2026, 4, 27, 15, 0))
      const { date, hour } = nowPT()
      expect(date).toBe('2026-04-27')
      expect(hour).toBe(15)
    })

    it('crosses midnight correctly', () => {
      vi.setSystemTime(ptInstant(2026, 4, 28, 0, 0)) // Tue 00:00 PT
      const { date, hour } = nowPT()
      expect(date).toBe('2026-04-28')
      expect(hour).toBe(0)
    })
  })

  describe('getTradingDate', () => {
    beforeEach(() => {
      vi.useFakeTimers()
    })
    afterEach(() => {
      vi.useRealTimers()
    })

    it('Monday 14:59 PT → Monday', () => {
      vi.setSystemTime(ptInstant(2026, 4, 27, 14, 59))
      expect(getTradingDate()).toBe('2026-04-27')
    })

    it('Monday 15:00 PT → Tuesday (boundary advances)', () => {
      vi.setSystemTime(ptInstant(2026, 4, 27, 15, 0))
      expect(getTradingDate()).toBe('2026-04-28')
    })

    it('Monday 15:05 PT → Tuesday', () => {
      vi.setSystemTime(ptInstant(2026, 4, 27, 15, 5))
      expect(getTradingDate()).toBe('2026-04-28')
    })

    it('Monday 23:59 PT → Tuesday', () => {
      vi.setSystemTime(ptInstant(2026, 4, 27, 23, 59))
      expect(getTradingDate()).toBe('2026-04-28')
    })

    it('Tuesday 0:00 PT → Tuesday', () => {
      vi.setSystemTime(ptInstant(2026, 4, 28, 0, 0))
      expect(getTradingDate()).toBe('2026-04-28')
    })

    it('Friday 14:59 PT → Friday', () => {
      vi.setSystemTime(ptInstant(2026, 5, 1, 14, 59))
      expect(getTradingDate()).toBe('2026-05-01')
    })

    it('Friday 15:00 PT → next Monday (weekend snap)', () => {
      vi.setSystemTime(ptInstant(2026, 5, 1, 15, 0))
      expect(getTradingDate()).toBe('2026-05-04') // 5/2 Sat → 5/4 Mon
    })

    it('Saturday anytime → next Monday', () => {
      vi.setSystemTime(ptInstant(2026, 5, 2, 12, 0))
      expect(getTradingDate()).toBe('2026-05-04')
    })

    it('Sunday 14:59 PT → Monday (Sunday snaps forward)', () => {
      vi.setSystemTime(ptInstant(2026, 5, 3, 14, 59))
      expect(getTradingDate()).toBe('2026-05-04')
    })

    it('Sunday 15:00 PT → Monday (advance lands on Mon)', () => {
      vi.setSystemTime(ptInstant(2026, 5, 3, 15, 0))
      expect(getTradingDate()).toBe('2026-05-04')
    })
  })
})
