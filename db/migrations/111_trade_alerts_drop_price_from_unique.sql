-- 111_trade_alerts_drop_price_from_unique.sql
-- Remove price from the trade_alerts backfill unique constraint.
--
-- Previously: (ticker, source, direction, price, created_at)
-- Now:        (ticker, source, direction, created_at)
--
-- Why: When TV's continuous contract rolls, all historical prices shift.
-- A post-rollover CSV backfill has the same alerts at slightly different prices.
-- With price in the unique key, the upsert creates duplicates instead of updating.
-- Without price, the upsert correctly matches and updates the price in place.

SET search_path TO public;

DROP INDEX IF EXISTS idx_trade_alerts_backfill_unique;

CREATE UNIQUE INDEX idx_trade_alerts_backfill_unique
ON trade_alerts (ticker, source, direction, created_at);
