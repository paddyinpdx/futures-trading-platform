-- 155_add_alert_origin_tracking.sql
--
-- Add explicit origin tracking to trade_alerts so backtests can choose between
-- "backfill alerts only" (default) and "live alerts only" without conflating
-- the two when both exist for the same date range.
--
-- Background: the existing `replaced_by_backfill_id` column only tracks the
-- FORWARD direction ("this row was replaced by backfill X"). After a backfill
-- runs, both the original live row (now soft-replaced) and the new backfill
-- row coexist, but only the backfill row is structurally distinguishable as
-- "active" (via `replaced_by_backfill_id IS NULL`). There's no BACKWARD
-- pointer telling us "this row was created by backfill X" vs received live.
--
-- This migration adds that backward pointer:
--   created_by_backfill_id IS NULL     => row received live (webhook)
--   created_by_backfill_id IS NOT NULL => row inserted by a CSV backfill run
--
-- Combined with `replaced_by_backfill_id`, BT queries can be:
--   backfill-only: WHERE created_by_backfill_id IS NOT NULL
--                    AND replaced_by_backfill_id IS NULL
--   live-only:     WHERE created_by_backfill_id IS NULL
--                  (replaced status doesn't matter — live rows are preserved
--                   on soft-replace, so backtesting live includes both
--                   currently-active and soft-replaced live rows)
--
-- LIMITATION: existing trade_alerts rows all get NULL (we can't reliably
-- reconstruct origin for historical data). A backtest with
-- alert_origin='backfill' will return zero rows for date ranges that have
-- not been re-backfilled since this migration. Going forward, every
-- backfill insert will populate this column.

SET search_path TO public;

ALTER TABLE trade_alerts
    ADD COLUMN created_by_backfill_id INTEGER NULL
        REFERENCES backfill_history(id) ON DELETE SET NULL;

-- Index supports the backfill-only filter, which is the BT default. The
-- WHERE clause restricts the index to backfill-origin rows (small partial
-- index — pre-migration rows and all live rows post-migration are excluded).
-- Leading columns (ticker, created_at) match the actual search keys for the
-- backtest query, so the planner can do index range scans for a session
-- window on a given ticker.
CREATE INDEX idx_trade_alerts_created_by_backfill
    ON trade_alerts (ticker, created_at)
    WHERE created_by_backfill_id IS NOT NULL;
