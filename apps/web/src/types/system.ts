export interface TunnelStatus {
  healthy: boolean
  configured: boolean
  error?: string
}

/**
 * Market status from the API - SINGLE SOURCE OF TRUTH for market open/closed.
 * Uses pandas_market_calendars for accurate holiday detection.
 */
export interface MarketStatus {
  /** Whether the market is open RIGHT NOW */
  is_open: boolean
  /** Whether today is a trading day (not weekend/holiday) */
  is_trading_day: boolean
  /** ISO datetime when market opens/opened today */
  market_open: string | null
  /** ISO datetime when market closes/closed today */
  market_close: string | null
  /** Reason for closure if closed (e.g., "Weekend", "Martin Luther King Jr. Day") */
  reason: string | null
}

export interface SystemStatus {
  status: string
  tts_available: boolean
  database_connected: boolean
  trading_enabled: boolean
  connected_clients: number
  mock_time_enabled: boolean
  mock_time?: string
  gaps: Array<{
    ticker: string
    distance: number
    direction: string
    fill_price: number
    created_at: string
  }>
  tunnel?: TunnelStatus
}
