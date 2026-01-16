-- ============================================================================
-- RENAME P&L COLUMNS
-- ============================================================================
-- Rename option-specific P&L columns to generic names since they're used for
-- all instrument types (options, futures, stocks).
-- ============================================================================

-- Rename columns
ALTER TABLE trades RENAME COLUMN option_pnl_pct TO pnl_pct;
ALTER TABLE trades RENAME COLUMN option_pnl_dollars TO pnl_dollars;

-- Update comments
COMMENT ON COLUMN trades.pnl_pct IS '[Performance] P&L as percentage';
COMMENT ON COLUMN trades.pnl_dollars IS '[Performance] P&L in dollars';
