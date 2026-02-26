// Trading Profile Types

export interface PositionSettings {
  ticker: string // 'SPY', 'QQQ', 'MES', 'MNQ'
  quantity: number // Number of contracts/shares
}

// stop_loss_points: Always positive, always means "points against the trade".
// e.g., stop_loss_points: 10 = exit if price moves 10 points against position.
// Direction handling is automatic (code calculates correct stop price for longs/shorts).

// EMA exit settings
export interface EMAExitSettings {
  enabled: boolean
  timeframe: string // '5m', '1h', etc.
  period: number // EMA period (8, 21, etc.)
  reclaim_minutes?: number // Minutes price must hold above EMA
  loss_buffer_points?: number // Points buffer before EMA exit triggers
}

// Scale-out settings for tiered profit taking (HLS only)
export interface ScaleOutSettings {
  enabled: boolean
  targets: Array<{ points: number; quantity: number }>
  tighter_stop_trigger?: number | null
  tighter_stop_points?: number
}

// Unified take profit settings
export interface KeyLevelSettings {
  enabled: boolean
  quantity: number // Exact contracts to close at key level
}

export interface RemainderSettings {
  enabled: boolean
  points: number // Close remaining at X pts from open
}

export interface TighterStopSettings {
  enabled: boolean
  stop_points: number // Move stop to X pts against entry
  trigger_points: number // When profit reaches this, tighten stop
}

export interface TakeProfitSettings {
  min_level_distance_points: number
  key_level?: KeyLevelSettings
  remainder?: RemainderSettings
  tighter_stop?: TighterStopSettings
}

// Consolidated exit settings - 1:1 with UI controls
export interface ExitSettings {
  // Stop loss in points against the trade (always positive)
  stop_loss_points?: number
  // Unified take profit
  take_profit?: TakeProfitSettings
  // EMA-based exit
  ema_exit?: EMAExitSettings
  // Scale-out (HLS only)
  scale_out?: ScaleOutSettings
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
}

// HLS has additional levels field
export interface HLSAlertTypeConfig extends AlertTypeConfig {
  levels?: string[]
}

export interface TradingProfileSettings {
  position?: PositionSettings
  qualification: {
    alert_types?: {
      rev?: AlertTypeConfig | boolean // REV + REVM reversal alerts
      mac?: AlertTypeConfig | boolean
      orb?: AlertTypeConfig | boolean
      hls?: HLSAlertTypeConfig | boolean // Prior RTH High/Low Scalp
      fvgrev?: AlertTypeConfig | boolean // FVG zone reversal alerts
      fvgmo?: AlertTypeConfig | boolean // FVG momentum alerts (15m continuation)
    }
    gates?: {
      ranging_market?: { enabled: boolean; mode?: 'block_all' | 'block_opposing_momentum_only' }
      opposing_zone_wall?: { enabled: boolean; min_health?: number; max_distance?: number }
      freight_train?: { enabled: boolean }
      choppiness?: { enabled: boolean; max_choppiness?: number }
      adx_exhaustion?: { enabled: boolean }
      conviction_fading?: { enabled: boolean }
      duplicate_rev_direction?: { enabled: boolean }
      rev_counter_fvgrev?: { enabled: boolean; max_distance?: number }
      level_congestion?: { enabled: boolean }
    }
  }
  management: {
    // All exit settings consolidated here
    exit_settings?: ExitSettings
    // Other settings
    max_open_trades?: number
    daily_loss_limit?: number | null
    allow_opening_trades_during_extended_hours?: boolean
    close_trades_at_end_of_rth?: boolean
    only_close_rev_on_dir_change?: boolean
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
