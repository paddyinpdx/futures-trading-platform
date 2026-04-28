/** A single partial exit in a partial exit sequence */
export interface PartialExit {
  sequence: number
  quantity: number
  exit_price: number
  exit_reason: string
  points: number
  pnl_dollars: number
  closed_at: string
  level_tvid?: string | null
  closed_by_ref?: string | null
}

/** Trade alert metadata from TradingView */
export interface TradeAlertInfo {
  source: string | null
  tvid: string
  zone_tvid?: string | null
  tv_alert_message?: string | null
}

/** Stop loss information */
export interface StopInfo {
  price: number | null
  level: string | null
  tvid?: string | null
  updated_at?: string | null
}

/** Structural level metadata for a take profit target */
export interface TargetLevel {
  name: string
  tvid?: string | null
  updated_at?: string | null
}

/** A unified take profit target */
export interface Target {
  points: number
  quantity: number
  price: number // Computed absolute price for display
  level: TargetLevel
  origin: string // "auto" | "manual" | "placeholder" | "tentative"
  status: string // "pending" or "filled"
}

/** A target as edited in the dialog/editor — flatter than Target. */
export interface EditableTarget {
  points: number
  quantity: number
  level?: string
  price?: number
  displayName?: string
}

export interface Position {
  id: string
  opened_at: string
  closed_at?: string
  ticker: string
  trading_account: string
  direction: 'long' | 'short'
  // Instrument type: 'future' for MES/MNQ, 'stock' for SPY/QQQ (derived from ticker)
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
  peak_pnl_pts: number
  peak_pnl_dollars: number
  max_drawdown_pts: number
  max_drawdown_dollars: number
  exit_reason?: string
  tighter_stop_triggered: boolean
  tags: string
  manual: boolean
  qualification_details: Record<string, unknown> | null
  trade_alert: TradeAlertInfo | null
  price_source: string
  price_updated_at?: string
  // Price-based management fields
  price_profit_target?: number | null
  stop?: StopInfo | null
  // Scale-out fields
  initial_quantity?: number
  remaining_quantity?: number
  partial_exits?: PartialExit[] // For open trades with partial closes
  realized_pnl_dollars?: number // Sum of P&L from partial exits
  exits?: PartialExit[] // For closed trades (all exits)
  targets?: Target[] // Tiered take profit targets
  status?: 'pending' | 'open' | 'closing' | 'closed' | 'cancelled' | 'expired' | 'invalidated'
  // Pending order fields
  limit_price?: number | null
  approval_required?: boolean
  backtest_run_id?: string | null
  trade_mode?: 'live' | 'paper' | 'sim'
  // Server-computed carry-over flag (trade opened on a prior trading day)
  is_carried_over?: boolean
  // IBKR resolved contract ticker (e.g., "MNQM6")
  contract_ticker?: string | null
}

export interface PositionsPnL {
  open_count: number
  closed_count: number
  total_pnl_dollars: number
  total_points?: number
  exit_breakdown: Record<string, number>
}
