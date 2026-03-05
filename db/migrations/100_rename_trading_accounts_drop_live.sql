-- Migration 100: Rename trading_account values and drop vestigial live column
--
-- Part of: Eliminate system.yml (config simplification)
-- - "Demo" → "Paper" (paper trading)
-- - "Brokerage" → "Live" (live trading)
-- - "Backtest" stays as-is
-- - Drop `live` column (always false, never used)

SET search_path TO public;

-- Rename trading_account values
UPDATE trades SET trading_account = 'Paper' WHERE trading_account = 'Demo';
UPDATE trades SET trading_account = 'Live' WHERE trading_account = 'Brokerage';

-- Drop vestigial live column
ALTER TABLE trades DROP COLUMN IF EXISTS live;
