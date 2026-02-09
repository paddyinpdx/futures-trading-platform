// Backtest Run Types

export interface BacktestResults {
  total_trades: number
  wins: number
  losses: number
  breakevens?: number
  win_rate: number
  total_pnl_dollars: number
  total_pnl_pct?: number
  avg_win_pct?: number
  avg_loss_pct?: number
  profit_factor: number
  max_drawdown_pct: number
  alerts_processed?: number
  alerts_skipped?: number
  tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
  time_of_day_analysis?: Record<
    string,
    { count: number; wins: number; win_rate: number; total_pnl: number; avg_pnl: number }
  >
  daily_results?: Array<{ date: string; trades: number; pnl: number; win_rate: number }>
}

export interface EquityDayMetrics {
  max_profit: number
  max_profit_ts: number | null
  max_drawdown: number
  max_drawdown_ts: number | null
  final_pnl: number
  curve: [number, number][] // [ts_ms, equity]
}

export interface BacktestRun {
  id: string
  profile_name: string | null
  config_snapshot: Record<string, unknown>
  date_range_start: string
  date_range_end: string
  ticker: string
  instrument_type: string
  quantity: number
  status: 'running' | 'completed' | 'failed' | 'cancelled'
  started_at: string
  completed_at: string | null
  error_message: string | null
  results: BacktestResults | null
  data_availability: { price_coverage?: PriceCoverageDay[] } | null
  equity_metrics: Record<string, EquityDayMetrics> | null
}

export interface BacktestRunListResponse {
  runs: BacktestRun[]
  total: number
}

export interface BacktestCompareRequest {
  run_ids: string[]
}

export interface BacktestRequest {
  date?: string
  date_range?: {
    start: string
    end: string
  }
  profile_name?: string
  settings_override?: Record<string, unknown>
  trade_alert_qualification?: Record<string, unknown>
  mode?: string
  ticker?: string
  instrument_type?: string
  quantity?: number
}

// Data Availability types
export interface DataRequirement {
  data_type: string
  ticker: string
  name: string | null
  status: 'ok' | 'partial' | 'missing'
  coverage_pct: number
  available: number
  expected: number
  priority: string
  details: string
  /** Max distance (points) for zones to be considered relevant (only on zones requirement) */
  proximity_threshold?: number
}

export interface DataAvailabilityResponse {
  profile_name: string
  start_date: string
  end_date: string
  can_proceed: boolean
  has_gaps: boolean
  summary: string
  requirements: DataRequirement[]
}

export interface PriceCoverageDay {
  date: string
  expected_points: number
  covered_points: number
  coverage_pct: number
  check_range: string
  significant_gaps: Array<
    { start: string; end: string; duration: string; missing_points: number; trades_open?: string[] }
  >
  minor_gap_count: number
  minor_missing_points: number
}
