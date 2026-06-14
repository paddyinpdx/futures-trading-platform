import {
  DEFAULT_EMATAG_EXIT,
  DEFAULT_FVGREV_EXIT,
  DEFAULT_HTFPVTSWP_EXIT,
  DEFAULT_LRCTAG_EXIT,
  hasEnabledTradeSource,
  normalizeProfileExits,
} from '@/lib/profileExits'
import type { TradingProfileSettings } from '@/types/profile'
import { describe, expect, it } from 'vitest'

function baseSettings(): TradingProfileSettings {
  return {
    position: { ticker: 'MNQ', quantity: 2 },
    qualification: { alert_types: {} },
    management: { max_open_contracts_rth: 2 },
  }
}

describe('normalizeProfileExits', () => {
  it('fills null base stop + take_profit on a partially-configured source (the 0-pt DEFAULT)', () => {
    const s = baseSettings()
    // Exactly the corrupted shape that produced the 2026-06-01 0-pt backtest:
    // tighter stop set, but base stop.initial and take_profit left null. `null`
    // (not undefined) mirrors the JSONB the API returns; cast to bypass the
    // stricter compile-time type.
    s.qualification.alert_types = {
      fvgrev: {
        enabled: true,
        exit_settings: {
          stop_loss: {
            initial: null,
            tighter: { enabled: true, stop_points: 1, trigger_points: 50 },
            stop_on_tp_points: 0,
          },
          take_profit: null,
        },
      },
    } as unknown as TradingProfileSettings['qualification']['alert_types']

    const changed = normalizeProfileExits(s)

    expect(changed).toBe(true)
    const fv = s.qualification.alert_types!.fvgrev
    if (typeof fv === 'boolean' || !fv) throw new Error('fvgrev should be an object')
    expect(fv.exit_settings?.stop_loss?.initial).toBe(DEFAULT_FVGREV_EXIT.stop_loss!.initial)
    expect(fv.exit_settings?.take_profit?.fixed_twotp).toEqual(
      DEFAULT_FVGREV_EXIT.take_profit!.fixed_twotp,
    )
    // Operator's optional tighter-stop edit is preserved, not clobbered.
    expect(fv.exit_settings?.stop_loss?.tighter).toEqual({
      enabled: true,
      stop_points: 1,
      trigger_points: 50,
    })
  })

  it('fills defaults for HTF sources and reports per-source defaults', () => {
    const s = baseSettings()
    s.qualification.alert_types = {
      fvgrev: { enabled: true, exit_settings: DEFAULT_FVGREV_EXIT },
      lrctag: { enabled: false, exit_settings: {} },
      htfpvtswp: { enabled: false },
    }

    const changed = normalizeProfileExits(s)

    expect(changed).toBe(true)
    const at = s.qualification.alert_types!
    expect((at.lrctag as { exit_settings?: unknown }).exit_settings).toMatchObject({
      stop_loss: { initial: DEFAULT_LRCTAG_EXIT.stop_loss!.initial },
      take_profit: { fixed_twotp: DEFAULT_LRCTAG_EXIT.take_profit!.fixed_twotp },
    })
    expect((at.htfpvtswp as { exit_settings?: unknown }).exit_settings).toMatchObject({
      stop_loss: { initial: DEFAULT_HTFPVTSWP_EXIT.stop_loss!.initial },
      take_profit: { fixed_twotp: DEFAULT_HTFPVTSWP_EXIT.take_profit!.fixed_twotp },
    })
  })

  it('is a no-op (returns false) when every source already has complete exits', () => {
    const s = baseSettings()
    s.qualification.alert_types = {
      fvgrev: { enabled: true, exit_settings: structuredClone(DEFAULT_FVGREV_EXIT) },
      lrctag: { enabled: false, exit_settings: structuredClone(DEFAULT_LRCTAG_EXIT) },
      htfpvtswp: { enabled: false, exit_settings: structuredClone(DEFAULT_HTFPVTSWP_EXIT) },
    }

    expect(normalizeProfileExits(s)).toBe(false)
  })

  it('skips a boolean source config (backend defaults it) without throwing', () => {
    const s = baseSettings()
    s.qualification.alert_types = { fvgrev: true }
    expect(normalizeProfileExits(s)).toBe(false)
  })

  it('never forces a take_profit onto EMATAG (the footgun) but fills its SL + ema_cross', () => {
    const s = baseSettings()
    // EMATAG arrives with only an enable flag — no exit_settings at all.
    s.qualification.alert_types = { fvgrev: { enabled: false }, ematag: { enabled: true } }

    const changed = normalizeProfileExits(s)

    expect(changed).toBe(true)
    const em = s.qualification.alert_types!.ematag!
    // The one real footgun: EMATAG rides to the 8/21 cross or EOD, so it must
    // keep NO fixed take-profit even after normalization.
    expect(em.exit_settings?.take_profit).toBeUndefined()
    expect(em.exit_settings?.stop_loss?.initial).toBe(DEFAULT_EMATAG_EXIT.stop_loss!.initial)
    expect(em.exit_settings?.ema_cross).toEqual(DEFAULT_EMATAG_EXIT.ema_cross)
  })
})

describe('hasEnabledTradeSource', () => {
  it('true when FVGREV is enabled (object form)', () => {
    const s = baseSettings()
    s.qualification.alert_types = {
      fvgrev: { enabled: true },
      lrctag: { enabled: false },
      htfpvtswp: { enabled: false },
    }
    expect(hasEnabledTradeSource(s)).toBe(true)
  })

  it('true when only an HTF source is enabled (the FVGREV-off screenshot case)', () => {
    const s = baseSettings()
    s.qualification.alert_types = {
      fvgrev: { enabled: false },
      lrctag: { enabled: true },
      htfpvtswp: { enabled: false },
    }
    expect(hasEnabledTradeSource(s)).toBe(true)
  })

  it('false when every source is disabled (blocks the save → clear toast, no 422)', () => {
    const s = baseSettings()
    s.qualification.alert_types = {
      fvgrev: { enabled: false },
      lrctag: { enabled: false },
      htfpvtswp: { enabled: false },
    }
    expect(hasEnabledTradeSource(s)).toBe(false)
  })

  it('tolerates the legacy boolean fvgrev form', () => {
    const s = baseSettings()
    s.qualification.alert_types = { fvgrev: true }
    expect(hasEnabledTradeSource(s)).toBe(true)
  })

  it('true when only EMATAG is enabled (passes the save guard standalone)', () => {
    const s = baseSettings()
    s.qualification.alert_types = {
      fvgrev: { enabled: false },
      fvgcbo: { enabled: false },
      lrctag: { enabled: false },
      htfpvtswp: { enabled: false },
      ematag: { enabled: true },
    }
    expect(hasEnabledTradeSource(s)).toBe(true)
  })
})
