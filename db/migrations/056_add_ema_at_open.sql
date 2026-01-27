-- Migration: Add ema_at_open to trades table
-- Stores the actual 5m 8 EMA price at trade entry time
-- Used to determine if trade opened on "right" or "wrong" side of EMA:
--   Longs: right side = entry_price >= ema_at_open
--   Shorts: right side = entry_price <= ema_at_open

SET search_path TO public;

ALTER TABLE trades ADD COLUMN IF NOT EXISTS ema_at_open DECIMAL(10, 2);

COMMENT ON COLUMN trades.ema_at_open IS 'The 5m 8 EMA price at trade entry time';
