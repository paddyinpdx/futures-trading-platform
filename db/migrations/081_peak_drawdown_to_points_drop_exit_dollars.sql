-- Migration 081: Convert peak/drawdown from percentage to points, drop trade_exits.pnl_dollars
-- The system only displays points and dollars (never percentages).
-- Every consumer was converting pct → points. Store points directly.
-- trade_exits.pnl_dollars is derivable from pnl_points * multiplier * quantity.

SET search_path TO public;

-- Convert existing percentage values to points, then rename columns
UPDATE trades
SET peak_pnl_pct = ROUND(peak_pnl_pct / 100 * entry_price, 2)
WHERE peak_pnl_pct != 0 AND entry_price IS NOT NULL AND entry_price != 0;

UPDATE trades
SET max_drawdown_pct = ROUND(max_drawdown_pct / 100 * entry_price, 2)
WHERE max_drawdown_pct != 0 AND entry_price IS NOT NULL AND entry_price != 0;

ALTER TABLE trades RENAME COLUMN peak_pnl_pct TO peak_pnl_pts;
ALTER TABLE trades RENAME COLUMN max_drawdown_pct TO max_drawdown_pts;

-- Update column comments
COMMENT ON COLUMN public.trades.peak_pnl_pts IS '[Performance] Highest P&L in points reached during trade';
COMMENT ON COLUMN public.trades.max_drawdown_pts IS '[Performance] Largest drawdown in points during trade';

-- Drop derivable column from trade_exits
ALTER TABLE trade_exits DROP COLUMN pnl_dollars;
