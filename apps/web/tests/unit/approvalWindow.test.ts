/**
 * Pins the Dashboard banner's gate logic. Same shape as the backend
 * utils.time.is_inside_window so the two stay in lockstep on each minute
 * boundary.
 */
import { isInsideApprovalWindow } from '@/utils/approvalWindow'
import { describe, expect, it } from 'vitest'

describe('isInsideApprovalWindow', () => {
  it('returns false when window is null', () => {
    expect(isInsideApprovalWindow(null, '07:00')).toBe(false)
  })

  it('returns false when window is undefined', () => {
    expect(isInsideApprovalWindow(undefined, '07:00')).toBe(false)
  })

  it('returns false when window.enabled=false even with valid times', () => {
    expect(
      isInsideApprovalWindow({ enabled: false, start: '06:30', end: '07:30' }, '07:00'),
    ).toBe(false)
  })

  it('treats missing enabled as truthy (matches Pydantic default in TimeWindow)', () => {
    // Backend TimeWindow defaults enabled=True; frontend type has optional enabled.
    // If the field is omitted from the API payload, we should still gate on times.
    expect(
      isInsideApprovalWindow({ start: '06:30', end: '07:30' }, '07:00'),
    ).toBe(true)
  })

  it('returns true when nowHHMM is strictly inside window', () => {
    expect(
      isInsideApprovalWindow({ enabled: true, start: '06:30', end: '07:30' }, '07:00'),
    ).toBe(true)
  })

  it('start boundary is inclusive', () => {
    expect(
      isInsideApprovalWindow({ enabled: true, start: '06:30', end: '07:30' }, '06:30'),
    ).toBe(true)
  })

  it('end boundary is inclusive', () => {
    expect(
      isInsideApprovalWindow({ enabled: true, start: '06:30', end: '07:30' }, '07:30'),
    ).toBe(true)
  })

  it('returns false one minute before start', () => {
    expect(
      isInsideApprovalWindow({ enabled: true, start: '06:30', end: '07:30' }, '06:29'),
    ).toBe(false)
  })

  it('returns false one minute after end', () => {
    expect(
      isInsideApprovalWindow({ enabled: true, start: '06:30', end: '07:30' }, '07:31'),
    ).toBe(false)
  })

  it('returns false when start is empty even if enabled=true', () => {
    expect(
      isInsideApprovalWindow(
        { enabled: true, start: '', end: '07:30' } as never,
        '07:00',
      ),
    ).toBe(false)
  })

  it('returns false when end is empty even if enabled=true', () => {
    expect(
      isInsideApprovalWindow(
        { enabled: true, start: '06:30', end: '' } as never,
        '07:00',
      ),
    ).toBe(false)
  })
})
