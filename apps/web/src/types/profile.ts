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

export interface TakeProfitSettings {
  min_level_distance_points: number
  key_level?: KeyLevelSettings
  remainder?: RemainderSettings
  fallback_pts?: number | null // If no KL target within this distance, use as fixed TP
}

// Consolidated exit settings - 1:1 with UI controls
export interface ExitSettings {
  // Stop loss (initial + optional tighter stop)
  stop_loss?: StopLossSettings
  // Unified take profit
  take_profit?: TakeProfitSettings
}

export interface RestrictionCriterion {
  id: string // UUID for UI key
  type: 'price' | 'time'
  operator: 'above' | 'below' | 'after' | 'before'
  ticker?: string // For price type: 'SPX', 'MES', 'MNQ'
  value: number | string // Price number or time string "HH:MM" in PT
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
  quality_bypass_window_threshold?: number | null // REV quality score (0-100) to bypass window
}

// MAC-specific exit settings (independent of profile-level exits)
export interface MACExitSettings {
  stop_loss?: { initial: number }
  tp1?: { points: number; quantity: number }
  tp2?: { points: number; quantity: number }
  sma_exit?: { enabled: boolean; period: number; threshold_points: number }
}

// MAC alert type config extends base with strategy-specific settings
export interface MACAlertTypeConfig extends AlertTypeConfig {
  same_dir_policy?: 'strict' | 'tp_continuation' | 'any_after_exit'
  subordinate_to_fvgrev?: boolean
  exit_settings?: MACExitSettings
}

// FVGREV alert type config
export interface FVGREVAlertTypeConfig extends AlertTypeConfig {
  rev_dc_exit_enabled?: boolean
  power_dc_exit_enabled?: boolean
}

// BBREV alert type config
export interface BBREVAlertTypeConfig extends AlertTypeConfig {
  source?: string
  stop_initial?: number
  tighter_trigger?: number | null
  sma_exit_enabled?: boolean
}

export interface TradingProfileSettings {
  position?: PositionSettings
  qualification: {
    alert_types?: {
      rev?: AlertTypeConfig | boolean // REV + REVM reversal alerts
      fvgrev?: FVGREVAlertTypeConfig | boolean // FVG zone reversal alerts
      mac?: MACAlertTypeConfig | boolean // Overnight EMA cross alerts
      bbrev?: BBREVAlertTypeConfig | boolean // BB %B crossover alerts
    }
    gates?: {
      ranging_market?: { enabled: boolean; mode?: 'block_all' | 'block_opposing_momentum_only' }
      freight_train?: { enabled: boolean }
      choppiness?: { enabled: boolean; max_choppiness?: number }
      adx_exhaustion?: { enabled: boolean }
      opposing_conviction?: { enabled: boolean }
      level_congestion?: {
        enabled: boolean
        congestion_distance?: number
        cluster_distance?: number
        cross_ticker?: {
          enabled: boolean
          ticker: string
          weight: number
        }
      }
    }
  }
  management: {
    exit_settings?: ExitSettings
    max_open_contracts_rth?: number
    max_open_contracts_overnight?: number | null
    daily_loss_limit?: number | null
    allow_opening_trades_during_extended_hours?: boolean
    close_trades_at_end_of_rth?: boolean
    last_entry_time_during_rth?: string | null
    restrictions?: RestrictionCriterion[]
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
