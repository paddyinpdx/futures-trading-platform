/**
 * Dashboard "today vs historical" branching is driven by
 * useSystemStore.isGlobalDateToday() / .isHistoricalMode(), which compare the
 * store's globalDate to the trading-session-aware "today" from
 * utils/tradingDate.ts.
 *
 * These tests exercise the contract that the Dashboard relies on: when the
 * user picks a non-today date, the store reports historical mode, and Dashboard
 * code paths branch accordingly. The full Dashboard render is too heavy/brittle
 * for a unit test, but the branching logic lives entirely in the store —
 * verifying it here covers the Dashboard's date branches at the source.
 */
import { useSystemStore } from '@/stores/useSystemStore'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

beforeEach(() => {
  vi.useFakeTimers()
  // Pin to a Wednesday at 10:00 AM PT (a normal trading day, well before 15:00 PT).
  // Apr 22 2026 was a Wednesday.
  vi.setSystemTime(new Date('2026-04-22T17:00:00Z')) // 10:00 PT
  // Reset store globalDate to whatever today's trading date is.
  useSystemStore.getState().resetGlobalDate()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('Dashboard date branches — useSystemStore.isGlobalDateToday()', () => {
  it('returns true when globalDate equals the current trading date', () => {
    expect(useSystemStore.getState().isGlobalDateToday()).toBe(true)
  })

  it('returns false after setGlobalDate to a past trading date', () => {
    useSystemStore.getState().setGlobalDate('2026-04-15')
    expect(useSystemStore.getState().isGlobalDateToday()).toBe(false)
  })

  it('returns true again after resetGlobalDate', () => {
    useSystemStore.getState().setGlobalDate('2026-04-15')
    expect(useSystemStore.getState().isGlobalDateToday()).toBe(false)

    useSystemStore.getState().resetGlobalDate()
    expect(useSystemStore.getState().isGlobalDateToday()).toBe(true)
  })

  it('flips when system time crosses 15:00 PT (next session begins)', () => {
    // Before 15:00 PT — globalDate is Wed 2026-04-22
    expect(useSystemStore.getState().globalDate).toBe('2026-04-22')
    expect(useSystemStore.getState().isGlobalDateToday()).toBe(true)

    // Advance past 15:00 PT — trading date rolls to Thu 2026-04-23.
    // The stored globalDate (Wed) is now historical relative to "now".
    vi.setSystemTime(new Date('2026-04-22T22:01:00Z')) // 15:01 PT
    expect(useSystemStore.getState().isGlobalDateToday()).toBe(false)
    expect(useSystemStore.getState().isHistoricalMode()).toBe(true)
  })
})

describe('Dashboard date branches — useSystemStore.isHistoricalMode()', () => {
  it('is the inverse of isGlobalDateToday()', () => {
    expect(useSystemStore.getState().isHistoricalMode()).toBe(false)

    useSystemStore.getState().setGlobalDate('2026-04-15')
    expect(useSystemStore.getState().isHistoricalMode()).toBe(true)

    useSystemStore.getState().resetGlobalDate()
    expect(useSystemStore.getState().isHistoricalMode()).toBe(false)
  })
})

describe('Dashboard date branches — globalDate initialization', () => {
  it('uses trading-session-aware default (not midnight calendar date)', () => {
    // Before 15:00 PT — trading date = current calendar date in PT
    vi.setSystemTime(new Date('2026-04-22T17:00:00Z'))
    useSystemStore.getState().resetGlobalDate()
    expect(useSystemStore.getState().globalDate).toBe('2026-04-22')

    // After 15:00 PT — trading date advances to the next weekday
    vi.setSystemTime(new Date('2026-04-22T22:30:00Z'))
    useSystemStore.getState().resetGlobalDate()
    expect(useSystemStore.getState().globalDate).toBe('2026-04-23')
  })

  it('after-15:00 PT on Friday rolls to Monday (weekend snap)', () => {
    // Apr 24 2026 is Friday. 15:30 PT == 22:30 UTC.
    vi.setSystemTime(new Date('2026-04-24T22:30:00Z'))
    useSystemStore.getState().resetGlobalDate()
    expect(useSystemStore.getState().globalDate).toBe('2026-04-27') // Monday
  })
})
