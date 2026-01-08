export interface TunnelStatus {
  healthy: boolean
  configured: boolean
  error?: string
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

export interface DailyReport {
  report_date: string
  total_trades: number
  wins: number
  losses: number
  breakevens: number
  win_rate: number
  total_pnl_pct: number
  total_pnl_dollars: number
  avg_win_pct: number
  avg_loss_pct: number
  profit_factor: number
  largest_win_pct: number
  largest_loss_pct: number
  generated_at: string
}

export interface SimulationStatus {
  active: boolean
  session_id?: string
  simulation_time?: string
  speed?: number
  status?: string
  progress?: {
    total: number
    processed: number
    percent: number
  }
}
