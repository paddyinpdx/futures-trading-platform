-- Remove unused columns from trades and market_conditions tables
--
-- Drops columns that have all NULL values and no code references:
-- - trades: 11 columns (outcome tracking, entry context - never implemented)
-- - market_conditions: 2 columns (version, tv_alert_message - never used)
--
-- Also removes associated indexes and constraints for dropped columns.

-- ============================================================================
-- Step 1: Drop indexes on columns being removed
-- ============================================================================

DROP INDEX IF EXISTS idx_trades_outcome;
DROP INDEX IF EXISTS idx_trades_time_of_day;
DROP INDEX IF EXISTS idx_trades_conditions_score;
DROP INDEX IF EXISTS idx_trades_level_distance;
DROP INDEX IF EXISTS idx_trades_gap_context;

-- ============================================================================
-- Step 2: Drop constraints on columns being removed
-- ============================================================================

ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_outcome;
ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_entry_time_of_day;

-- ============================================================================
-- Step 3: Drop unused columns from trades table
-- ============================================================================

-- Outcome tracking (never implemented - exit_reason and option_pnl_pct already capture this)
ALTER TABLE trades DROP COLUMN IF EXISTS outcome;
ALTER TABLE trades DROP COLUMN IF EXISTS outcome_pnl_pct;
ALTER TABLE trades DROP COLUMN IF EXISTS outcome_reason;

-- Max excursion tracking (never implemented - peak_pnl_pct and max_drawdown_pct partially overlap)
ALTER TABLE trades DROP COLUMN IF EXISTS max_favorable_pnl_pct;
ALTER TABLE trades DROP COLUMN IF EXISTS max_adverse_pnl_pct;

-- Entry context tracking (never implemented)
ALTER TABLE trades DROP COLUMN IF EXISTS entry_conditions_score;
ALTER TABLE trades DROP COLUMN IF EXISTS entry_time_of_day;
ALTER TABLE trades DROP COLUMN IF EXISTS entry_nearest_level_distance;
ALTER TABLE trades DROP COLUMN IF EXISTS entry_gap_context;

-- ============================================================================
-- Step 4: Drop unused columns from market_conditions table
-- ============================================================================

ALTER TABLE market_conditions DROP COLUMN IF EXISTS version;
ALTER TABLE market_conditions DROP COLUMN IF EXISTS tv_alert_message;

-- ============================================================================
-- Step 5: Add/update column comments for logical grouping documentation
-- ============================================================================

-- Identity & Metadata
COMMENT ON COLUMN trades.id IS 'Primary key';
COMMENT ON COLUMN trades.trade_alert_confidence_id IS '[Identity] FK to trade_alert_confidences - NULL for manual trades';
COMMENT ON COLUMN trades.schwab_account IS '[Identity] Account name: Demo, Brokerage, Roth IRA';
COMMENT ON COLUMN trades.manual IS '[Identity] True if manually opened by user, false if triggered by alert';
COMMENT ON COLUMN trades.tags IS '[Identity] Comma-separated tags from signal qualification';
COMMENT ON COLUMN trades.config_snapshot IS '[Identity] Trading config snapshot at trade open time';

-- Trade Setup
COMMENT ON COLUMN trades.ticker IS '[Setup] Underlying symbol (SPX, SPY)';
COMMENT ON COLUMN trades.direction IS '[Setup] Trade direction: bullish or bearish';
COMMENT ON COLUMN trades.option_type IS '[Setup] Option type: call or put';
COMMENT ON COLUMN trades.strike IS '[Setup] Option strike price';
COMMENT ON COLUMN trades.option_symbol IS '[Setup] Full OCC option symbol';

-- Entry Data
COMMENT ON COLUMN trades.opened_at IS '[Entry] Timestamp when trade was opened';
COMMENT ON COLUMN trades.entry_price IS '[Entry] SPX/underlying price at entry';
COMMENT ON COLUMN trades.entry_option_price IS '[Entry] Option price paid at entry';
COMMENT ON COLUMN trades.entry_delta IS '[Entry] Option delta at entry';
COMMENT ON COLUMN trades.entry_gamma IS '[Entry] Option gamma at entry';
COMMENT ON COLUMN trades.entry_iv IS '[Entry] Implied volatility at entry';
COMMENT ON COLUMN trades.entry_time_value IS '[Entry] Time value component at entry';
COMMENT ON COLUMN trades.entry_price_mode IS '[Entry] Order type: market, limit_spx, limit_option';
COMMENT ON COLUMN trades.limit_price IS '[Entry] Limit price for pending orders';
COMMENT ON COLUMN trades.entry_order_id IS '[Entry] Schwab order ID for live entry orders';

-- Exit Configuration
COMMENT ON COLUMN trades.management_mode IS '[Exit Config] Trade management mode: scalper, runner, aggressive, etc.';
COMMENT ON COLUMN trades.target_mode IS '[Exit Config] Target calculation: option_pct or spx_price';
COMMENT ON COLUMN trades.profit_target_pct IS '[Exit Config] Profit target as option % gain';
COMMENT ON COLUMN trades.stop_loss_pct IS '[Exit Config] Stop loss as option % loss';
COMMENT ON COLUMN trades.spx_profit_target IS '[Exit Config] SPX price profit target';
COMMENT ON COLUMN trades.spx_stop_loss IS '[Exit Config] SPX price stop loss';
COMMENT ON COLUMN trades.stop_loss_option_price IS '[Exit Config] Stop loss at specific option price';
COMMENT ON COLUMN trades.profit_target_option_price IS '[Exit Config] Profit target at specific option price';
COMMENT ON COLUMN trades.breakeven_mode IS '[Exit Config] Breakeven mode: option_pct or spx_price';
COMMENT ON COLUMN trades.spx_breakeven_price IS '[Exit Config] SPX price for breakeven lock';

-- Exit Data
COMMENT ON COLUMN trades.closed_at IS '[Exit] Timestamp when trade was closed';
COMMENT ON COLUMN trades.exit_price IS '[Exit] SPX/underlying price at exit';
COMMENT ON COLUMN trades.exit_option_price IS '[Exit] Option price received at exit';
COMMENT ON COLUMN trades.exit_gamma IS '[Exit] Option gamma at exit';
COMMENT ON COLUMN trades.exit_iv IS '[Exit] Implied volatility at exit';
COMMENT ON COLUMN trades.exit_reason IS '[Exit] Why trade closed: target, stop, manual, time_decay, etc.';
COMMENT ON COLUMN trades.exit_order_id IS '[Exit] Schwab order ID for live exit orders';

-- Performance Tracking
COMMENT ON COLUMN trades.status IS '[Performance] Trade status: open, closed, pending';
COMMENT ON COLUMN trades.underlying_pnl IS '[Performance] P&L in underlying points';
COMMENT ON COLUMN trades.option_pnl_pct IS '[Performance] P&L as option percentage';
COMMENT ON COLUMN trades.option_pnl_dollars IS '[Performance] P&L in dollars (per contract)';
COMMENT ON COLUMN trades.peak_pnl_pct IS '[Performance] Highest P&L % reached during trade';
COMMENT ON COLUMN trades.max_drawdown_pct IS '[Performance] Largest drawdown % during trade';
COMMENT ON COLUMN trades.breakeven_triggered IS '[Performance] Whether breakeven stop was activated';

-- Execution Details
COMMENT ON COLUMN trades.live IS '[Execution] True if real orders placed, false if simulated';
COMMENT ON COLUMN trades.price_source IS '[Execution] Option price source: live (Schwab) or simulated';
