export interface Trade {
  id: string
  alert_id: string
  opened_at: string
  closed_at: string | null
  ticker: string
  direction: 'long' | 'short'
  entry_price: number
  exit_price: number | null
  // Instrument info (derived from ticker)
  instrument_type: 'future' | 'stock'
  contract_multiplier: number
  tighter_stop_triggered: boolean
  profit_target_pct: number | null
  stop_loss_pct: number
  max_drawdown_pts: number
  peak_pnl_pts: number
  // Post-migration 145: entry order ids live on trade_brackets.ibkr_entry_order_id
  // (bigint) and are no longer surfaced individually on the trade payload.
  action: string | null
  action_reason: string | null
  exit_reason: string | null
  pnl_pct: number | null
  pnl_dollars: number | null
  status: 'open' | 'closed'
  manual: boolean
}
