export interface Position {
  id: string
  opened_at: string
  closed_at?: string
  ticker: string
  trading_account: string
  direction: 'long' | 'short'
  // Instrument type: 'future' for MES1/MNQ1, 'stock' for SPY/QQQ (derived from ticker)
  instrument_type: 'future' | 'stock'
  quantity: number
  contract_multiplier: number
  entry_price: number
  exit_price?: number
  current_price?: number
  // Points change from entry (direction-aware: positive = profit)
  points: number
  pnl_pct: number
  pnl_dollars: number
  peak_pnl_pct: number
  peak_pnl_dollars: number
  max_drawdown_pct: number
  max_drawdown_dollars: number
  profit_target?: number | null
  stop_loss?: number
  exit_reason?: string
  breakeven_triggered: boolean
  is_live: boolean
  tags: string
  manual: boolean
  raw_confidence: number | null
  qualified_confidence: number | null
  qualification_details: Record<string, unknown> | null
  alert_source: string | null
  price_source: string
  price_updated_at?: string
  // Price-based management fields
  price_profit_target?: number | null
  price_stop_loss?: number | null
  breakeven_mode: 'price_pct' | 'price_level'
  price_breakeven?: number | null
}

export interface PositionsPnL {
  open_count: number
  closed_count: number
  breakeven_count: number
  total_pnl_dollars: number
  exit_breakdown: Record<string, number>
}
