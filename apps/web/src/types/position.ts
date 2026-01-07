/**
 * Quote source metadata for price transparency.
 * Shows where price/Greeks data came from in the waterfall:
 * schwab -> db -> thetadata -> calculated
 */
export interface QuoteSourceMetadata {
  /** Primary price source: "schwab", "db", "thetadata", "calculated", or "unknown" */
  price_source: 'schwab' | 'db' | 'thetadata' | 'calculated' | 'unknown'
  /** Timestamp when the quote was captured */
  price_source_timestamp?: string
  /** Greeks source: "live" (from broker), "stored" (from DB), "estimated" (calculated) */
  greeks_source: 'live' | 'stored' | 'estimated' | 'unknown'
  /** IV source: "market" (live), "stored" (from DB), "estimated" (calculated), "default" (hardcoded) */
  iv_source: 'market' | 'stored' | 'estimated' | 'default' | 'unknown'
  /** Fallback chain showing which sources were tried */
  fallback_chain?: Array<{
    source: string
    status: 'success' | 'failed' | 'skipped'
    reason?: string
  }>
}

export interface Position {
  id: string
  opened_at: string
  closed_at?: string
  ticker: string
  trading_account: string
  direction: 'bullish' | 'bearish'
  // Instrument type: 'option' for SPX/SPY, 'future' for MES1/MNQ1, 'stock' for future equities
  instrument_type: 'option' | 'future' | 'stock'
  contract_multiplier: number
  // Option-specific fields (null/undefined for futures/stocks)
  option_type?: 'call' | 'put' | null
  strike?: number | null
  entry_price: number
  exit_price?: number
  entry_option_price?: number | null  // Null for futures/stocks
  entry_delta?: number | null
  entry_iv?: number | null
  entry_gamma?: number | null
  current_price?: number
  current_option_price?: number | null
  current_delta?: number | null
  current_iv?: number | null
  current_gamma?: number | null
  exit_option_price?: number | null
  exit_iv?: number | null
  exit_gamma?: number | null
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
  // Quote source metadata for transparency
  entry_quote_source?: QuoteSourceMetadata
  exit_quote_source?: QuoteSourceMetadata
  current_quote_source?: QuoteSourceMetadata
}

export interface PositionsPnL {
  open_count: number
  closed_count: number
  breakeven_count: number
  total_pnl_dollars: number
}
