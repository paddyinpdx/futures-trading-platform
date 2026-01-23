-- Migration 048: Drop legacy exit columns from trades table
--
-- These columns have been replaced by the exit_settings JSONB column.
-- All exit configuration is now stored in exit_settings:
--   - stop_loss.static_price (replaces price_stop_loss)
--   - take_profit.static_price (replaces price_profit_target)
--   - breakeven.mode (replaces breakeven_mode)
--   - breakeven.static_price (replaces price_breakeven)
--
-- The percentage-based columns (profit_target_pct, stop_loss_pct) were already
-- deprecated and unused.

SET search_path TO public;

-- Drop legacy exit columns
ALTER TABLE trades DROP COLUMN IF EXISTS profit_target_pct;
ALTER TABLE trades DROP COLUMN IF EXISTS stop_loss_pct;
ALTER TABLE trades DROP COLUMN IF EXISTS price_profit_target;
ALTER TABLE trades DROP COLUMN IF EXISTS price_stop_loss;
ALTER TABLE trades DROP COLUMN IF EXISTS breakeven_mode;
ALTER TABLE trades DROP COLUMN IF EXISTS price_breakeven;
