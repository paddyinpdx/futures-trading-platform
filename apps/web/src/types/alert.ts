export interface Alert {
  id: string
  timestamp: string
  ticker: string
  source: string
  message: string
  direction: 'long' | 'short' | null
  confidence: number | null // Legacy field, deprecated
  price: number | null
  alert_type: 'trade' | 'level' | 'zone' | 'price'
  icons?: string
  // Confidence tracking fields
  raw_score?: number | null
  qualification_details?: Record<string, unknown> | null
  has_trade?: boolean // True when trade exists (computed, not stored)
  traded?: boolean // Alias for has_trade (backend field name)
  trade_approval_required?: boolean // True when trade was created with restrictions
  trade_skip_reason?: string | null // Why a qualified alert was blocked from trading
}

export interface SourceFilterInfo {
  profile_name: string
  from_backtest: boolean
}
