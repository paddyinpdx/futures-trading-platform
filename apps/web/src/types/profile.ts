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
  stop_points: number // Move stop to X pts against entry
  trigger_points: number // When profit reaches this, tighten stop
}

// Stop loss settings (initial + optional tighter stop)
export interface StopLossSettings {
  initial?: number // Points against trade (always positive)
  tighter?: TighterStopSettings
  stop_on_tp_points?: number | null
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

// Consolidated exit settings - 1:1 with UI controls
export interface ExitSettings {
  // Stop loss (initial + optional tighter stop)
  stop_loss?: StopLossSettings
  // Unified take profit
  take_profit?: TakeProfitSettings
  // When true (default), close opposing-direction trades on the same ticker
  // from any trade-opening family (FVGREV + HTFMR) before opening a new trade.
  close_opposite_dir_trades_before_opening?: boolean
}

export interface TimeWindow {
  enabled?: boolean // Whether this window is active (default true for backward compat)
  start: string // "HH:MM" PT (inclusive)
  end: string // "HH:MM" PT (inclusive)
  label?: string // Rationale for this window (shown in UI tooltip)
}

// Configuration for a single alert type
export interface AlertTypeConfig {
  enabled: boolean
  allowed_windows?: TimeWindow[]
}

// FVGREV alert type config
export type FVGREVAlertTypeConfig = AlertTypeConfig

// BBREV alert type config
export interface BBREVAlertTypeConfig extends AlertTypeConfig {
  source?: string
  stop_initial?: number
  tighter_trigger?: number | null
  sma_exit_enabled?: boolean
}

// HTF Mean Reversion subsystem — counter-trend trades off LRCTAG / HTFPVTSWP
// alerts. See plans/htfmr-implementation.md for the design.
export interface HTFMRSourceSettings {
  enabled: boolean
  sides: Array<'upper' | 'lower'>
  require_slope_with_trend?: boolean
  tp1_pts: number
  tp2_pts: number
  sl_pad_pts: number
}

export interface HTFMRZoneSettings {
  width_pts: number
  near_offset_pts: number
}

export interface HTFMRSourcesSettings {
  lrctag: HTFMRSourceSettings
  htfpvtswp: HTFMRSourceSettings
}

export interface HTFMRSettings {
  enabled: boolean
  sources: HTFMRSourcesSettings
  zone: HTFMRZoneSettings
  window_hr: number
  fvg_overlap_lookback_hr: number
  source_dedup_window_min: number
}

export interface TradingProfileSettings {
  position?: PositionSettings
  qualification: {
    alert_types?: {
      fvgrev?: FVGREVAlertTypeConfig | boolean // FVG zone reversal alerts
      bbrev?: BBREVAlertTypeConfig | boolean // BB %B crossover alerts
    }
  }
  management: {
    exit_settings?: ExitSettings
    max_open_contracts_rth?: number
    max_open_contracts_overnight?: number | null
    daily_loss_limit?: number | null
    allow_opening_trades_during_extended_hours?: boolean
    extended_hours_start?: 'post_1300' | 'post_1500'
    close_trades_before_on_session?: boolean
    go_flat_friday?: boolean
    last_entry_time_during_rth?: string | null
    approval_window?: TimeWindow | null
  }
  htfmr?: HTFMRSettings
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
