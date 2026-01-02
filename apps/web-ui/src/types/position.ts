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
  entry_delta: number
  entry_iv: number | null
  entry_gamma: number | null
  current_price?: number
  current_option_price?: number
  current_delta?: number | null
  current_iv?: number | null
  current_gamma?: number | null
  exit_option_price?: number
  exit_iv: number | null
  exit_gamma: number | null
  pnl_pct: number
  pnl_dollars: number
  peak_pnl_pct: number
  peak_pnl_dollars: number
  max_drawdown_pct: number
  max_drawdown_dollars: number
  profit_target?: number | null
  stop_loss?: number
  stop_loss_option_price?: number | null
  profit_target_option_price?: number | null
  exit_reason?: string
  breakeven_triggered: boolean
  management_mode: string
  is_live: boolean
  tags: string
  manual: boolean
  raw_confidence: number | null
  qualified_confidence: number | null
  qualification_details: any | null
  price_source: string
  price_updated_at?: string
  // SPX price management fields
  target_mode: 'spx_price' | 'option_pct'
  spx_profit_target?: number | null
  spx_stop_loss?: number | null
  breakeven_mode: 'spx_price' | 'option_pct'
  spx_breakeven_price?: number | null
}

export interface PositionsPnL {
  open_count: number
  closed_count: number
  breakeven_count: number
  total_pnl_dollars: number
}
