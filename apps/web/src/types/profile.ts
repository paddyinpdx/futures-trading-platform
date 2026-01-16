// Trading Profile Types

export type InstrumentType = 'option' | 'future' | 'stock'

export type StrikeSelection = 'ATM' | '1_OTM' | '2_OTM' | '1_ITM'

export interface PositionSettings {
  ticker: string                              // 'SPX', 'SPY', 'MES1', 'MNQ1', etc.
  instrument_type: InstrumentType             // 'option', 'future', or 'stock'
  quantity: number                            // Number of contracts/shares
  strike_selection: StrikeSelection           // For options: ATM, 1_OTM, etc.
}

export interface ExitCondition {
  watch_ticker: string                           // 'SPX', 'MES1', 'MNQ1', etc.
  level_name?: string                            // Dynamic level: '2d_vwap', '5m8EMA', 'prior_rth_low', etc.
  level_offset?: number                          // Points offset from level: -5 for "5 below", +3 for "3 above"
  static_price?: number                          // Static target price
  points_from_entry?: number                     // Points relative to entry
  condition_name?: string                        // Market condition: 'momentum_state'
  condition_value?: string                       // Expected value: 'bearish', 'bullish'
  zone_type?: 'demand' | 'supply'               // Zone-based trigger
  zone_entry_points?: number                     // Points into zone to trigger (e.g., 5 = 5pts into zone)
  zone_above?: number                            // Points above target for zone tolerance
  zone_below?: number                            // Points below target for zone tolerance
  trigger_on?: 'tick' | 'close'                 // When to trigger
  invalidate_zone_above?: number                 // Skip if entry within N pts above target
  invalidate_zone_below?: number                 // Skip if entry within N pts below target
}

export interface ExitSettings {
  take_profit?: ExitCondition
  stop_loss?: ExitCondition
  breakeven_trigger?: ExitCondition
}

export interface RestrictionCriterion {
  id: string                                    // UUID for UI key
  type: 'price' | 'time'
  operator: 'above' | 'below' | 'after' | 'before'
  ticker?: string                              // For price type: 'SPX', 'MES1', 'MNQ1'
  value: number | string                       // Price number or time string "HH:MM" in PT
}

export interface TradingProfileSettings {
  position?: PositionSettings
  qualification: {
    min_confidence: number
    alert_types?: {
      reversals?: boolean
      death_cross?: boolean
      golden_cross?: boolean
      orb?: boolean
    }
    level_context?: {
      threshold?: number
      max_bonus?: number
      max_penalty?: number
      resistance_penalty?: number
      weights?: Record<string, number>
    }
    hard_rejections?: {
      bullish_at_resistance_distance?: number
      bearish_at_support_distance?: number
    }
    conditions?: {
      min_volatility_percentile?: number
      block_freight_train?: boolean
      opinion_boost?: {
        prime?: number
        developing?: number
        weak?: number
      }
      overextension_boost?: {
        high?: number
        extreme?: number
      }
      deceleration_boost?: number
    }
    fvg?: {
      in_zone_bonus?: number
    }
  }
  management: {
    profit_target_pct?: number | null
    stop_loss_pct: number
    max_open_trades?: number
    breakeven?: {
      enabled: boolean
      trigger_pct?: number
      lock_pct?: number
    }
    trailing?: {
      enabled: boolean
      trigger_pct?: number
      trail_pct?: number
    }
    exit_on_loss_of_ema?: {
      ema?: number
      reclaim_minutes?: number
    }
    eod_risk_close?: {
      enabled: boolean
      minutes_before_close?: number
      min_itm_points?: number
    }
    // Direction-specific exit settings
    long_exit_settings?: ExitSettings
    short_exit_settings?: ExitSettings
    // Legacy exit_settings (deprecated - use long/short_exit_settings)
    exit_settings?: ExitSettings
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
