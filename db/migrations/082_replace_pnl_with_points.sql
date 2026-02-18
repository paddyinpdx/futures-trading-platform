-- Migration: Replace pnl_pct/pnl_dollars with pnl_points
-- The system already stores raw points everywhere else (peak_pnl_pts, max_drawdown_pts,
-- trade_exits.pnl_points). Dollars and percentage are derivable from points + multiplier
-- + quantity + entry_price, so storing them redundantly is unnecessary.

SET search_path TO public;

ALTER TABLE trades ADD COLUMN pnl_points numeric(10,2);

-- Backfill: pnl_points = pnl_dollars / (multiplier * initial_quantity)
UPDATE trades SET pnl_points =
  CASE
    WHEN pnl_dollars IS NULL THEN NULL
    WHEN initial_quantity = 0 THEN 0
    ELSE ROUND(pnl_dollars / (
      CASE
        WHEN ticker = 'MES1' THEN 5
        WHEN ticker = 'MNQ1' THEN 2
        ELSE 1
      END * initial_quantity
    ), 2)
  END;

ALTER TABLE trades DROP COLUMN pnl_pct;
ALTER TABLE trades DROP COLUMN pnl_dollars;

COMMENT ON COLUMN public.trades.pnl_points IS '[Performance] P&L in points per contract (weighted avg across all exits)';
