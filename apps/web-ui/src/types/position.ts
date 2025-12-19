export interface Position {
  id: string
  opened_at: string
  closed_at?: string
  ticker: string
  schwab_account: string
  direction: 'bullish' | 'bearish'
  option_type: 'call' | 'put'
  strike: number
  entry_price: number
  exit_price?: number
  entry_option_price: number
  current_price?: number
  current_option_price?: number
  exit_option_price?: number
  pnl_pct: number
  pnl_dollars: number
  peak_pnl_pct: number
  max_drawdown_pct: number
  profit_target?: number | null
  stop_loss?: number
  exit_reason?: string
  breakeven_triggered: boolean
  management_mode: string
  is_live: boolean
  tags: string
  confidence: number
  original_confidence: number
  price_source: string
}

export interface PositionsPnL {
  open_count: number
  closed_count: number
  breakeven_count: number
  total_pnl_dollars: number
}
