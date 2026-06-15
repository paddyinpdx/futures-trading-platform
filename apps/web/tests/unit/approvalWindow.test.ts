/**
 * Pins the Dashboard banner's gate logic. Same shape as the backend
 * utils.time.is_inside_window so the two stay in lockstep on each minute
 * boundary.
 */
import { computeGateBanner, isInsideApprovalWindow } from '@/utils/approvalWindow'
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

  describe('wrapping window (start > end, spans midnight)', () => {
    const wrap = { enabled: true, start: '15:00', end: '13:00' }

    it('true in the evening segment (after start)', () => {
      expect(isInsideApprovalWindow(wrap, '18:00')).toBe(true)
    })

    it('true at the start boundary', () => {
      expect(isInsideApprovalWindow(wrap, '15:00')).toBe(true)
    })

    it('true across midnight', () => {
      expect(isInsideApprovalWindow(wrap, '00:00')).toBe(true)
    })

    it('true in the morning segment (before end)', () => {
      expect(isInsideApprovalWindow(wrap, '12:59')).toBe(true)
    })

    it('true at the end boundary', () => {
      expect(isInsideApprovalWindow(wrap, '13:00')).toBe(true)
    })

    it('false in the daytime gap between end and start', () => {
      expect(isInsideApprovalWindow(wrap, '14:00')).toBe(false)
      expect(isInsideApprovalWindow(wrap, '13:01')).toBe(false)
      expect(isInsideApprovalWindow(wrap, '14:59')).toBe(false)
    })
  })
})

describe('computeGateBanner', () => {
  const win = { enabled: true, start: '06:30', end: '07:30' }

  it('no banner when nothing gates (no window, no bias)', () => {
    const g = computeGateBanner(null, null, '07:00')
    expect(g.show).toBe(false)
    expect(g.headline).toBe('')
  })

  it('window only → both sides approval, collapsed with shared until-end', () => {
    const g = computeGateBanner(win, null, '07:00')
    expect(g.show).toBe(true)
    expect(g.long).toBe('approval')
    expect(g.short).toBe('approval')
    expect(g.headline).toBe('Trade Approval Required — Longs & Shorts (Until 0730)')
    expect(g.severity).toBe('approval')
  })

  it('outside window with bias off → no banner', () => {
    const g = computeGateBanner(win, { enabled: false, long: 'block', short: 'block' }, '08:00')
    expect(g.show).toBe(false)
  })

  it('bias short=approval, outside window → short-only, all-times annotation', () => {
    const g = computeGateBanner(win, { enabled: true, long: 'auto', short: 'approval' }, '08:00')
    expect(g.long).toBe('auto')
    expect(g.short).toBe('approval')
    expect(g.headline).toBe('Trade Approval Required — Shorts (All Times)')
  })

  it('bias long=block, outside window → longs blocked, deeper-red severity', () => {
    const g = computeGateBanner(null, { enabled: true, long: 'block', short: 'auto' }, '08:00')
    expect(g.long).toBe('block')
    expect(g.headline).toBe('Trading Blocked — Longs')
    expect(g.severity).toBe('block')
  })

  it('block one side + approval (bias) other → mixed "Trade Gating Active" headline', () => {
    const g = computeGateBanner(null, { enabled: true, long: 'block', short: 'approval' }, '08:00')
    expect(g.headline).toBe('Trade Gating Active — Longs (Blocked) & Shorts (Approval All Times)')
    expect(g.severity).toBe('block')
  })

  it('block one side + window-approval other → mixed headline names the window end', () => {
    const g = computeGateBanner(win, { enabled: true, long: 'block', short: 'auto' }, '07:00')
    expect(g.headline).toBe(
      'Trade Gating Active — Longs (Blocked) & Shorts (Approval Until 0730)',
    )
    expect(g.severity).toBe('block')
  })

  it('long window-driven + short bias → distinct per-side annotations (the reported case)', () => {
    const win0900 = { enabled: true, start: '06:30', end: '09:00' }
    const g = computeGateBanner(
      win0900,
      { enabled: true, long: 'auto', short: 'approval' },
      '07:00',
    )
    expect(g.long).toBe('approval')
    expect(g.short).toBe('approval')
    expect(g.headline).toBe('Trade Approval Required — Longs (Until 0900) & Shorts (All Times)')
  })

  it('both sides blocked', () => {
    const g = computeGateBanner(null, { enabled: true, long: 'block', short: 'block' }, '08:00')
    expect(g.headline).toBe('Trading Blocked — Longs & Shorts')
  })
})
