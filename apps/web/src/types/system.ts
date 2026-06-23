/** Effective margin headroom for a manual order right now (server-computed,
 * shared with the placement-time margin gate so the dialog default can't drift). */
export interface OrderCapacity {
  in_rth: boolean
  cap: number
  margin_window: string
  open_contracts: number
  available: number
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
  /** Whether today is an FOMC meeting day */
  is_fomc_day: boolean
}

export interface IBKRHealth {
  connected: boolean
  tickers: Record<string, number | null>
}

export interface WebhookHealth {
  reachable: boolean
  redis_connected: boolean
}

export interface SystemStatus {
  status: string
  tts_available: boolean
  database_connected: boolean
  trading_enabled: boolean
  connected_clients: number
  ibkr_connected?: boolean | null
  ibkr?: IBKRHealth | null
  webhook?: WebhookHealth | null
  is_market_open: boolean
  is_trading_day: boolean
  is_fomc_day: boolean
  active_rollovers: ContractRollover[]
}

export interface ContractRollover {
  id: number
  ticker: string
  roll_date: string
  expiration_date: string
  expiry_month: string
  expiry_year: number
  offset_points: number | null
  detected_at: string | null
  dismissed_at: string | null
  notes: string | null
}

/** Health status for a single data category */
export interface DataHealthCheck {
  status: 'ok' | 'warning' | 'error'
  count?: number
  total?: number
  expected?: string[]
  missing?: string[]
  stale?: string[]
  auto_calculated?: string[]
  threshold?: number
  last_updated?: string
  stale_minutes?: number
  reason?: string
}

/** Response for GET /alerts/check-qual-data endpoint */
export interface AlertsHealth {
  position_ticker: string
  profile: string
  overall_status: 'ok' | 'warning' | 'degraded' | 'error'
  /** Levels availability by source (KDL, VPL, MA, RVW, 2DVW) */
  levels: Record<string, DataHealthCheck>
  zones: DataHealthCheck
  warnings: string[]
}

/** One indicator's heartbeat liveness status. */
export interface IndicatorStatus {
  name: string
  /** Ticker reported by the most recent heartbeat (or expected ticker if never seen). */
  ticker: string
  /** Operator-registered ticker the indicator should be running on. */
  expected_ticker: string
  last_seen: string | null
  /** TF reported by the heartbeat payload (TV raw resolution: "1", "5", "60", "D"). */
  timeframe: string | null
  /** Operator-registered TF the indicator should be running on; null = no enforcement. */
  expected_timeframe: string | null
  status: 'ok' | 'warning' | 'error'
  detail: string | null
}

/** Response for GET /alerts/check-indicators-health endpoint */
export interface IndicatorsHealth {
  status: 'ok' | 'warning' | 'error'
  indicators: IndicatorStatus[]
}
