export interface Alert {
  id: string
  timestamp: string
  ticker: string
  source: string
  message: string
  direction: 'bullish' | 'bearish' | null
  confidence: number | null  // Legacy field, deprecated
  price: number | null
  alert_type: 'signal' | 'level' | 'zone' | 'price'
  icons?: string
  // New confidence tracking fields
  raw_score?: number | null
  qualified_score?: number | null
  qualification_details?: any | null
  has_trade?: boolean
  indicator_version?: string | null
}
