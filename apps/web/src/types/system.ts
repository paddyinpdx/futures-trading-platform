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
  /** Expected reporting cadence label for a level source (e.g. '5m', '4h', 'daily'). */
  expected_cadence?: string
}

/** Response for GET /alerts/check-qual-data endpoint */
export interface AlertsHealth {
  position_ticker: string
  profile: string
  overall_status: 'ok' | 'warning' | 'degraded' | 'error'
  /** Levels availability by source (KDL, VPL, MA, RVW, 2DVW) */
  levels: Record<string, DataHealthCheck>
  zones: DataHealthCheck
  /** Confluence directional-overlay feeds by source (RSIDIR, TRCDIR) */
  overlays?: Record<string, DataHealthCheck>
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

/** One expected (ticker, source) alert feed and whether it is arriving.
 *
 * `never_seen` is the bootstrap state — no observation since the last deploy, not a
 * failure — and `feed_closed` means the market is shut (weekend / maintenance halt /
 * holiday), so neither is alarming. Only `stale` is. Advisory: nothing here pages. */
export interface CoverageRecord {
  ticker: string
  source: string
  /** Chart TF the payload self-reported; null when the source's parser drops it. */
  tf: string | null
  last_seen: string | null
  age_min: number | null
  max_age_min: number
  feed_expected: boolean
  coverage_status: 'ok' | 'stale' | 'never_seen' | 'feed_closed'
}

/** Response for GET /alerts/coverage — deliberately has no top-level rollup `status`
 * key, because the health sidecar pages on `status != "ok"`. Display-only. */
export interface AlertCoverage {
  coverage: CoverageRecord[]
}

/** One level-source group: per-level weight overrides only (registry name → weight; absent =
 * the level's registry default). Weight 0 disables the level — there is no enable flag. */
export interface LevelSourceConfig {
  weights: Record<string, number>
}

/** GET /settings/confluence/levels-catalog — the display-grouped level catalog for the UI. A
 * group may mix sources, so each level carries its own source + its registry default weight. */
export type LevelCatalog = Array<{
  group: string
  levels: Array<{ source: string; name: string; label: string; default_weight: number }>
}>

/** GET/PUT /settings/confluence — native confluence engine config (advisory only, always on). */
export interface ConfluenceConfig {
  ticker: string
  proximity_pts: number
  per_source_vote_cap: number
  dynamic_level_max_age_min: number
  vwap_overlap_cluster_pts: number
  sources: Record<string, LevelSourceConfig>
  grade_bplus: number
  grade_a: number
  grade_aplus: number
  min_grade: 'B' | 'B+' | 'A' | 'A+'
  alert_dir: 'Both' | 'Long only' | 'Short only'
  require_vwap_for_grade: boolean
  cooldown_pts: number
  approach_pts: number
  use_rsi_overlay: boolean
  use_trc_overlay: boolean
  overlay_stale_min: number
  slope_deadband_pts: number
  slope_scale_pts: number
}

/** Prior-RTH failed-breakout reversal detector (advisory only). Only enabled/ticker/
 * rth_level are UI-exposed; the rest are backtest-decided constants in the JSON config. */
export interface PriorRthFailedBreakoutConfig {
  ticker: 'MES' | 'MNQ' | 'both'
  rth_level: 'high' | 'low' | 'both'
  takeout_mode: 'wick' | 'close'
  min_move_mes_pts: number
  min_move_mnq_pts: number
  run_start_pt: string
  min_hold_bars: number
  split_pt: string
  break_buffer_pts: number
  cooldown_min: number
}

/** GET/PUT /settings/scenarios — native scenario detectors config (advisory only). */
export interface ScenariosConfig {
  prior_rth_failed_breakout: PriorRthFailedBreakoutConfig
}
