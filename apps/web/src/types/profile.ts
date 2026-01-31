// Trading Profile Types

export interface PositionSettings {
  ticker: string // 'SPY', 'QQQ', 'MES1', 'MNQ1'
  quantity: number // Number of contracts/shares
}

// Note: ExitCondition has been removed. stop_loss is now a simple number (points from entry).
// Sign convention:
// - Negative = against the trade direction (normal stop loss), e.g., -10
// - Positive = in favor of the trade (profit protection), e.g., +5
// Direction handling is automatic (code flips for shorts).

// Breakeven settings - move stop to entry when trigger condition met
export interface BreakevenSettings {
  enabled: boolean
  trigger_type: 'points' | 'percentage' // Type of trigger
  trigger_value: number // Trigger value: points if type=points, percentage if type=percentage
  // Legacy fields (deprecated, for backward compat only)
  trigger_pct?: number
  lock_pct?: number
}

// Trailing stop settings
export interface TrailingSettings {
  enabled: boolean
  trigger_pct: number // P&L % to activate trailing (e.g., 15)
  trail_pct: number // Points behind peak to trail (e.g., 5)
}

// EMA exit settings
export interface EMAExitSettings {
  enabled: boolean
  timeframe: string // '5m', '1h', etc.
  period: number // EMA period (8, 21, etc.)
  reclaim_minutes?: number // Minutes price must hold above EMA
}

// Consolidated exit settings - 1:1 with UI controls
export interface ExitSettings {
  // Stop loss in points from entry (negative = against trade, positive = profit protection)
  stop_loss?: number
  // Percentage-based exits
  breakeven?: BreakevenSettings
  trailing?: TrailingSettings
  // EMA-based exit
  ema_exit?: EMAExitSettings
}

export interface RestrictionCriterion {
  id: string // UUID for UI key
  type: 'price' | 'time'
  operator: 'above' | 'below' | 'after' | 'before'
  ticker?: string // For price type: 'SPX', 'MES1', 'MNQ1'
  value: number | string // Price number or time string "HH:MM" in PT
}

// Configuration for a single alert type
export interface AlertTypeConfig {
  enabled: boolean
  trade_alert_ticker?: string | null // Ticker to watch for this alert type. null = use position ticker
}

export interface TradingProfileSettings {
  position?: PositionSettings
  qualification: {
    min_qualified_trade_alert_score: number
    alert_types?: {
      reversals?: AlertTypeConfig | boolean // boolean for backward compat
      death_cross?: AlertTypeConfig | boolean
      golden_cross?: AlertTypeConfig | boolean
      orb?: AlertTypeConfig | boolean
      level_reversal?: AlertTypeConfig | boolean // Internal level touch alerts
      fvg_reversal?: AlertTypeConfig | boolean // FVG zone reversal alerts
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
    // All exit settings consolidated here
    exit_settings?: ExitSettings
    // Other settings
    max_open_trades?: number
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
