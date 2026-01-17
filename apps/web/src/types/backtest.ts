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
  time_of_day_analysis?: Record<string, { count: number; wins: number; win_rate: number; total_pnl: number; avg_pnl: number }>
  daily_results?: Array<{ date: string; trades: number; pnl: number; win_rate: number }>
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
  data_availability: Record<string, PreflightDateData> | null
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
  save_run?: boolean
  data_availability?: Record<string, PreflightDateData>
}

// Preflight data check types
export interface PreflightCountsByType {
  total: number
  by_type: Record<string, number>
}

export interface PreflightDateData {
  trade_alerts: PreflightCountsByType
  market_conditions: PreflightCountsByType
  levels: PreflightCountsByType
  zones: PreflightCountsByType
  prices: PreflightCountsByType
}

export interface PreflightResponse {
  date: string
  end_date: string | null
  ticker: string | null
  trade_alerts: PreflightCountsByType
  market_conditions: PreflightCountsByType
  levels: PreflightCountsByType
  zones: PreflightCountsByType
  prices: PreflightCountsByType
  end_date_data: PreflightDateData | null
}
