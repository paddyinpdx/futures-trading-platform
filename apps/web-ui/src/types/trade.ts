export interface Trade {
  id: string
  alert_id: string
  opened_at: string
  closed_at: string | null
  ticker: string
  direction: 'bullish' | 'bearish'
  entry_price: number
  exit_price: number | null
  option_type: 'call' | 'put'
  strike: number
  entry_option_price: number
  exit_option_price: number | null
  entry_delta: number
  entry_time_value: number
  entry_iv: number | null
  entry_gamma: number | null
  exit_iv: number | null
  exit_gamma: number | null
  management_mode: string
  breakeven_triggered: boolean
  profit_target_pct: number | null
  stop_loss_pct: number
  max_drawdown_pct: number
  peak_pnl_pct: number
  option_symbol: string | null
  entry_order_id: string | null
  exit_order_id: string | null
  is_live: boolean
  tags: string
  action: string | null
  action_reason: string | null
  exit_reason: string | null
  underlying_pnl: number | null
  option_pnl_pct: number | null
  option_pnl_dollars: number | null
  status: 'open' | 'closed'
  confidence: number
}
