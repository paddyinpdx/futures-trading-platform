export interface SystemStatus {
  status: string
  tts_available: boolean
  database_connected: boolean
  trading_enabled: boolean
  connected_clients: number
}

export interface OptionsStatus {
  client_type: string
  live_trading: boolean
  underlying_price: number | null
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
