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
  /** True when the broker mirror's aux_price diverges from keryx intent —
   * signature of an external (IBKR mobile / TWS) edit. */
  from_ibkr?: boolean
  /** Stop-management trigger that caused the most recent modify. Drives
   * the level-row label on the trade card. */
  tightening_reason?: 'tighten_on_tp' | 'tighten_on_in_profit' | 'stale_trade_be' | null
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
  status: string // "pending" | "filled" | "cancelled" (cancelled per B5 — broker-sourced)
  /** True when the broker mirror's limit_price diverges from keryx intent —
   * signature of an external (IBKR mobile / TWS) edit. */
  from_ibkr?: boolean
}

/** One IBKR native bracket (parent + SL + TP) backing a slot of a Keryx trade.
 * Trades have one row per take-profit slot; the trade card joins
 * tp_rank back to targets[] for the TP price and reads stop.price for SL.
 *
 * Post-migration 145: per-leg status columns are gone. The backend derives
 * bracket lifecycle from keryx_orders + ibkr_orders and surfaces
 * the result in `derived_state`.
 */
export interface Bracket {
  id: string
  tp_rank: number // 1 or 2 (1-based)
  quantity: number
  ibkr_entry_order_id: number | null
  ibkr_stop_order_id: number | null
  ibkr_tp_order_id: number | null
  derived_state?: string | null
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
  manual: boolean
  qualification_details: Record<string, unknown> | null
  trade_alert: TradeAlertInfo | null
  price_updated_at?: string
  // Price-based management fields
  price_profit_target?: number | null
  stop?: StopInfo | null
  // Scale-out fields
  initial_quantity: number
  remaining_quantity?: number
  partial_exits?: PartialExit[] // For open trades with partial closes
  realized_pnl_dollars?: number // Sum of P&L from partial exits
  exits?: PartialExit[] // For closed trades (all exits)
  targets?: Target[] // Tiered take profit targets
  // Post-migration 145: status enum collapsed to 6 values; the former
  // 'expired' / 'invalidated' both fold into 'cancelled'.
  status?: 'pending_approval' | 'pending' | 'open' | 'closing' | 'closed' | 'cancelled'
  // Pending order fields (sourced from keryx_orders entry leg server-side)
  limit_price?: number | null
  /** True when the broker mirror's limit_price diverges from keryx intent —
   * signature of an external (IBKR mobile / TWS) edit on a pending trade. */
  limit_price_from_ibkr?: boolean
  backtest_run_id?: string | null
  trade_mode?: 'live' | 'paper' | 'sim'
  // Server-computed carry-over flag (trade opened on a prior trading day)
  is_carried_over?: boolean
  // IBKR resolved contract ticker (e.g., "MNQM6")
  contract_ticker?: string | null
  // Per-slot IBKR native brackets (parent + SL + TP)
  brackets?: Bracket[]
}

export interface PositionsPnL {
  open_count: number
  closed_count: number
  total_pnl_dollars: number
  total_points?: number
  exit_breakdown: Record<string, number>
}
