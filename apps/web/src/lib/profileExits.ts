import type { ExitSettings, StaleTradeBESettings, TradingProfileSettings } from '@/types/profile'

// Per-source smart exit defaults, mirroring the backend factory defaults in
// apps/api/schemas/trading_profiles.py. These seed the always-present SL/TP
// controls and `normalizeProfileExits` so a saved source can never carry a
// null base stop or take-profit (every IBKR bracket needs both).
export const DEFAULT_STALE_BE: StaleTradeBESettings = {
  enabled: true,
  minutes: 60,
  min_profit_points: 35,
  session: 'on',
}

export const DEFAULT_FVGREV_EXIT: ExitSettings = {
  stop_loss: { initial: 50 },
  take_profit: {
    min_level_distance_points: 20,
    fixed_twotp: { enabled: true, tp1_pts: 100, tp1_qty: 1, tp2_pts: 100, tp2_qty: 1 },
  },
  time_based: { enabled: true, stale_trade_be: { ...DEFAULT_STALE_BE } },
}

export const DEFAULT_FVGCBO_EXIT: ExitSettings = {
  stop_loss: { initial: 50 },
  take_profit: {
    min_level_distance_points: 20,
    fixed_twotp: { enabled: true, tp1_pts: 100, tp1_qty: 1, tp2_pts: 100, tp2_qty: 1 },
  },
}

export const DEFAULT_LRCTAG_EXIT: ExitSettings = {
  stop_loss: { initial: 80 },
  take_profit: {
    min_level_distance_points: 20,
    fixed_twotp: { enabled: true, tp1_pts: 120, tp1_qty: 1, tp2_pts: 260, tp2_qty: 1 },
  },
}

export const DEFAULT_HTFPVTSWP_EXIT: ExitSettings = {
  stop_loss: { initial: 80 },
  take_profit: {
    min_level_distance_points: 20,
    fixed_twotp: { enabled: true, tp1_pts: 150, tp1_qty: 1, tp2_pts: 300, tp2_qty: 1 },
  },
}

export const SOURCE_EXIT_DEFAULTS = {
  fvgrev: DEFAULT_FVGREV_EXIT,
  fvgcbo: DEFAULT_FVGCBO_EXIT,
  lrctag: DEFAULT_LRCTAG_EXIT,
  htfpvtswp: DEFAULT_HTFPVTSWP_EXIT,
} as const

const SOURCE_KEYS = ['fvgrev', 'fvgcbo', 'lrctag', 'htfpvtswp'] as const

/**
 * True if at least one trade-opening source (FVGREV / FVGCBO / LRCTAG /
 * HTFPVTSWP) is enabled. Mirrors the backend invariant
 * `ProfileSettings.at_least_one_pathway_enabled` so the UI can block a save
 * client-side with a clear message instead of surfacing a raw HTTP 422 dump.
 * Tolerates the legacy boolean form of `fvgrev`.
 */
export function hasEnabledTradeSource(settings: TradingProfileSettings): boolean {
  const alertTypes = settings.qualification?.alert_types
  if (!alertTypes) return false
  const isOn = (cfg: unknown): boolean =>
    typeof cfg === 'boolean'
      ? cfg
      : typeof cfg === 'object' && cfg !== null && (cfg as { enabled?: boolean }).enabled === true
  return SOURCE_KEYS.some((key) => isOn(alertTypes[key]))
}

/**
 * Fill the always-required base stop (`stop_loss.initial`) and `take_profit`
 * for every trade source whose stored config left them null — e.g. a profile
 * last saved before per-source exits, or one where the operator toggled only an
 * optional add-on (tighter stop) so the required fields were never written.
 *
 * Mutates `settings` in place (callers pass a deep clone) and returns true if
 * anything changed, so the caller can flag the profile dirty and let the
 * operator re-save the corrected shape. Without this, the always-displayed
 * SL/TP defaults are shown but not persisted, and a backtest/live trade runs
 * with no take-profit (the 2026-06-01 DEFAULT-profile 0-pt backtest).
 */
export function normalizeProfileExits(settings: TradingProfileSettings): boolean {
  const alertTypes = settings.qualification?.alert_types
  if (!alertTypes) return false

  let changed = false
  for (const key of SOURCE_KEYS) {
    const cfg = alertTypes[key]
    if (!cfg || typeof cfg !== 'object') continue // boolean/undefined → backend defaults it
    const def = SOURCE_EXIT_DEFAULTS[key]
    const exit: ExitSettings = (cfg.exit_settings ??= {})
    const stopLoss = (exit.stop_loss ??= {})
    if (stopLoss.initial == null) {
      stopLoss.initial = def.stop_loss?.initial
      changed = true
    }
    if (exit.take_profit == null) {
      exit.take_profit = JSON.parse(JSON.stringify(def.take_profit))
      changed = true
    }
  }
  return changed
}
