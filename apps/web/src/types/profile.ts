// Trading Profile Types

export interface RestrictionCriterion {
  id: string                                    // UUID for UI key
  type: 'price' | 'time'
  operator: 'above' | 'below' | 'after' | 'before'
  ticker?: string                              // For price type: 'SPX', 'MES1', 'MNQ1'
  value: number | string                       // Price number or time string "HH:MM" in PT
}

export interface TradingProfileSettings {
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
    time_adjustments?: {
      early_session?: number
      lunch_session?: number
      late_session?: number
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
