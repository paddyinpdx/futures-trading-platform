export interface Alert {
  id: string
  timestamp: string
  ticker: string
  source: string
  message: string
  direction: 'long' | 'short' | 'bullish' | 'bearish' | null
  bias?: 'bullish' | 'bearish' | null
  price: number | null
  alert_type: 'trade' | 'level' | 'zone' | 'price'
  icons?: string
  qualification_details?: Record<string, unknown> | null
  has_trade?: boolean // True when trade exists (computed, not stored)
  traded?: boolean // Alias for has_trade (backend field name)
  pending_approval?: boolean // True when the linked trade is in pending_approval state (alert fired during approval window)
  pending_entry?: boolean // True when the linked trade was approved/placed as a LMT entry, awaiting fill at IBKR (status 'pending')
  cancelled?: boolean // True when the linked trade was cancelled before filling (e.g. approval not granted)
  trade_skip_reason?: string | null // Why a qualified alert was blocked from trading
  confidence?: number // Alert confidence score (used for filtering)
  zone_id?: number | null // Keryx zone DB id (FVGREV only, null if zone never confirmed)
  pending_limit_retracement?: number | null // Fib retracement level of pending FVGREV limit order
}

export interface SourceFilterInfo {
  profile_name: string
  from_backtest: boolean
}
