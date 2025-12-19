export interface Alert {
  id: string
  timestamp: string
  ticker: string
  source: string
  message: string
  direction: 'bullish' | 'bearish' | null
  confidence: number | null
  price: number | null
  alert_type: 'signal' | 'level' | 'zone' | 'price'
  icons?: string
}
