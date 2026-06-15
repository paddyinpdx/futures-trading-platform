export interface PositionSettings {
  ticker: string // 'SPY', 'QQQ', 'MES', 'MNQ'
  quantity: number // Number of contracts/shares
}

// Unified take profit settings
export interface KeyLevelSettings {
  enabled: boolean
  max_targets: number // Max key level targets to resolve (1-5)
  distribution: number[] // Percentage per target position, must sum to 100
  min_target_spacing: number // Min points between consecutive targets (MES baseline)
}

export interface RemainderSettings {
  enabled: boolean
  points: number // Close remaining at X pts from open
  quantity?: number // Contracts to close. Omit = all remaining
}

export interface TighterStopSettings {
  enabled: boolean
  stop_points: number // Signed pts from entry: + = stop in profit, 0 = breakeven, − = in loss
  trigger_points: number // When profit reaches this, tighten stop
}

// Stop loss settings (initial + optional tighter stop)
export interface StopLossSettings {
  initial?: number // Points against trade (always positive — a risk distance)
  tighter?: TighterStopSettings
  stop_on_tp_points?: number | null // Signed pts from entry, same convention as tighter.stop_points
}

export interface FixedTwoTpSettings {
  enabled: boolean
  tp1_pts: number
  tp1_qty: number
  tp2_pts: number
  tp2_qty: number
}

export interface TakeProfitSettings {
  min_level_distance_points: number
  key_level?: KeyLevelSettings
  remainder?: RemainderSettings
  fallback_pts?: number | null // If no KL target within this distance, use as fixed TP
  fixed_twotp?: FixedTwoTpSettings // Mutually exclusive with key_level
}

// Move stop to break-even if the trade stalls (per-source, lives in time_based)
export interface StaleTradeBESettings {
  enabled: boolean
  minutes: number
  min_profit_points: number
  session: 'on' | 'rth' | 'both'
}

export interface EarlyAdverseExitSettings {
  enabled: boolean
  minutes: number
  adverse_points: number
}

export interface TimeBasedExitSettings {
  enabled: boolean
  early_adverse_exit?: EarlyAdverseExitSettings | null
  stale_trade_be?: StaleTradeBESettings | null
}

// 8/21-EMA-cross trend-death exit (EMATAG companion model). Close the whole
// position when the fast EMA is on the far side of the slow against the trade by
// at least min_separation_pts, on bar closes. Primary exit for EMATAG (no fixed
// TP) — captures the trend to its death or EOD.
export interface EmaCrossExitSettings {
  enabled: boolean
  ema_fast: number
  ema_slow: number
  timeframe: string
  min_separation_pts: number
}

// Consolidated exit settings - 1:1 with UI controls. Owned PER SOURCE now
// (qualification.alert_types.<source>.exit_settings) — there is no global
// management.exit_settings.
export interface ExitSettings {
  stop_loss?: StopLossSettings
  take_profit?: TakeProfitSettings
  time_based?: TimeBasedExitSettings | null
  ema_cross?: EmaCrossExitSettings // EMATAG only
}

export interface TimeWindow {
  enabled?: boolean // Whether this window is active (default true for backward compat)
  start: string // "HH:MM" PT (inclusive)
  end: string // "HH:MM" PT (inclusive)
  label?: string // Rationale for this window (shown in UI tooltip)
}

export type DirectionPolicy = 'auto' | 'approval' | 'block'

export interface DirectionalBias {
  enabled?: boolean // Master switch; off = both directions auto
  long?: DirectionPolicy
  short?: DirectionPolicy
}

// Configuration for a single alert type
export interface AlertTypeConfig {
  enabled: boolean
  allowed_windows?: TimeWindow[]
}

// FVGREV alert type config — owns its exits + its direction-change close row.
export interface FVGREVAlertTypeConfig extends AlertTypeConfig {
  exit_settings?: ExitSettings
  closes_lrctag?: boolean
  closes_htfpvtswp?: boolean
  closes_ematag?: boolean
}

// FVGCBO (compression-breakout continuation) — peer of FVGREV. Owns its exits.
// No close-row flags: FVGREV+FVGCBO are one single-directional FVG book
// (hardcoded) and FVGCBO mirrors FVGREV's HTF-yield row.
export interface FVGCBOAlertTypeConfig extends AlertTypeConfig {
  exit_settings?: ExitSettings
}

// Shared shape for the two HTF mean-reversion sources (LRCTAG, HTFPVTSWP). The
// reversal is confirmed in-Pine; Keryx keeps the DB-bound entry gates + each
// source's own exits. lrctag/htfpvtswp are independent instances.
export interface HTFMeanReversionAlertConfig extends AlertTypeConfig {
  fvg_overlap_lookback_hr?: number
  source_dedup_window_min?: number
  exit_settings?: ExitSettings
}

export interface LRCTAGAlertConfig extends HTFMeanReversionAlertConfig {
  closes_fvgrev?: boolean
  closes_htfpvtswp?: boolean
}

export interface HTFPVTSWPAlertConfig extends HTFMeanReversionAlertConfig {
  closes_fvgrev?: boolean
  closes_lrctag?: boolean
}

// Higher-TF regime gate for EMATAG entries (4H-200-SMA slope). Gate ON only when
// |slope over the lookback| ≥ min_slope_pts (flat HTF = ranging → skip EMATAG).
export interface EMATagRegimeGateSettings {
  enabled: boolean
  sma_timeframe: string
  sma_period: number
  slope_lookback_bars: number
  min_slope_pts: number
}

// EMATAG (5m EMA-tag trend-continuation) — a NATIVE detector source (no TV
// indicator). Carries entry-detection dials, an HTF regime gate, its own exits
// (wide backstop SL + 8/21-cross, NO fixed TP), and a 4-way direction-change
// close row. Mirrors EMATagAlertConfig in apps/api/schemas/trading_profiles.py.
export interface EMATagAlertConfig extends AlertTypeConfig {
  slope_pts?: number
  slope_lookback_bars?: number
  tag_dist?: number
  ema8_slope_tol?: number
  steep_slope_pts?: number
  cooldown_min?: number
  regime_gate?: EMATagRegimeGateSettings
  exit_settings?: ExitSettings
  closes_fvgrev?: boolean
  closes_fvgcbo?: boolean
  closes_lrctag?: boolean
  closes_htfpvtswp?: boolean
}

export interface TradingProfileSettings {
  position?: PositionSettings
  qualification: {
    alert_types?: {
      fvgrev?: FVGREVAlertTypeConfig | boolean // FVG zone reversal
      fvgcbo?: FVGCBOAlertTypeConfig | boolean // FVG compression-breakout continuation
      lrctag?: LRCTAGAlertConfig // linreg σ-band HTF mean-reversion
      htfpvtswp?: HTFPVTSWPAlertConfig // HTF pivot-sweep mean-reversion
      ematag?: EMATagAlertConfig // 5m EMA-tag trend-continuation (native detector)
    }
  }
  management: {
    max_open_contracts_rth?: number
    max_open_contracts_overnight?: number | null
    daily_loss_limit?: number | null
    allow_opening_trades_during_extended_hours?: boolean
    extended_hours_start?: 'post_1300' | 'post_1500'
    close_trades_before_on_session?: boolean
    go_flat_friday?: boolean
    last_entry_time_during_rth?: string | null
    approval_window?: TimeWindow | null
    directional_bias?: DirectionalBias | null
  }
}

export interface TradingProfile {
  name: string
  settings: TradingProfileSettings
  is_active: boolean
  is_system: boolean
  description: string | null
  created_at: string
  updated_at: string
}

export interface TradingProfileCreate {
  name: string
  settings: TradingProfileSettings
  description?: string
}

export interface TradingProfileUpdate {
  settings: TradingProfileSettings
  description?: string
}

export interface TradingProfileDuplicate {
  new_name: string
  description?: string
}
