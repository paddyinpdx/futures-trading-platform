import type {
  EMATagRegimeGateSettings,
  ExitSettings,
  StaleTradeBESettings,
  TradingProfileSettings,
} from '@/types/profile'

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

// EMATAG is the lone source with NO fixed take-profit: it rides to the 8/21-EMA
// cross or EOD, with a wide backstop SL as the catastrophe cap (not a profit
// cap). `take_profit` is intentionally omitted — `normalizeExit` below must NOT
// force one on (the one real footgun).
export const DEFAULT_EMATAG_EXIT: ExitSettings = {
  stop_loss: { initial: 150 },
  ema_cross: { enabled: true, ema_fast: 8, ema_slow: 21, timeframe: '5m', min_separation_pts: 20 },
}

// EMATAG's HTF regime-gate default (backtest-validated 4H-200-SMA / 48h-lookback /
// min_slope 60; gate off by default — forward-test first). Kept here with the other
// EMATAG defaults so the magic numbers live in exactly one place.
export const DEFAULT_EMATAG_REGIME_GATE: EMATagRegimeGateSettings = {
  enabled: false,
  sma_timeframe: '4h',
  sma_period: 200,
  slope_lookback_bars: 12,
  min_slope_pts: 60,
}

export const SOURCE_EXIT_DEFAULTS = {
  fvgrev: DEFAULT_FVGREV_EXIT,
  fvgcbo: DEFAULT_FVGCBO_EXIT,
  lrctag: DEFAULT_LRCTAG_EXIT,
  htfpvtswp: DEFAULT_HTFPVTSWP_EXIT,
  ematag: DEFAULT_EMATAG_EXIT,
} as const

const SOURCE_KEYS = ['fvgrev', 'fvgcbo', 'lrctag', 'htfpvtswp', 'ematag'] as const

/**
 * True if at least one trade-opening source (FVGREV / FVGCBO / LRCTAG /
 * HTFPVTSWP / EMATAG) is enabled. Mirrors the backend invariant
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
    // Only sources whose default carries a take-profit get one materialized.
    // EMATAG intentionally has NO fixed TP (it rides to the 8/21 cross or EOD);
    // forcing one here would corrupt its exit model — the one real footgun.
    if (def.take_profit != null && exit.take_profit == null) {
      exit.take_profit = JSON.parse(JSON.stringify(def.take_profit))
      changed = true
    }
    // EMATAG's ema_cross is its primary exit — materialize it like the others
    // materialize take_profit, so the validated default persists on save.
    if (def.ema_cross != null && exit.ema_cross == null) {
      exit.ema_cross = JSON.parse(JSON.stringify(def.ema_cross))
      changed = true
    }
  }
  return changed
}
