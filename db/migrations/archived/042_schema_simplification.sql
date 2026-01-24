-- Migration: Schema Simplification
-- Date: 2026-01-16
-- Description:
--   1. Rename underlying_prices table to prices
--   2. Change direction values from bullish/bearish to long/short
--   3. Remove unused/redundant columns from trades table:
--      - underlying_pnl (legacy from options, have pnl_dollars/pnl_pct)
--      - management_mode (legacy, now in profile exit settings)
--      - exit_order_id (not implemented, all NULL)
--      - target_mode (always resolve to price at entry)
--      - entry_price_mode (implied by limit_price presence)
--      - instrument_type (derive from ticker)
--      - contract_multiplier (code mapping from ticker)
--      - exit_settings (redundant with config_snapshot)

SET search_path TO public;

-- ============================================================================
-- PHASE 1: Rename underlying_prices to prices
-- ============================================================================

ALTER TABLE underlying_prices RENAME TO prices;

-- Update indexes to match new table name
ALTER INDEX idx_underlying_prices_latest RENAME TO idx_prices_latest;
ALTER INDEX idx_underlying_prices_ticker_time RENAME TO idx_prices_ticker_time;

-- Update sequence name
ALTER SEQUENCE underlying_prices_id_seq RENAME TO prices_id_seq;

-- ============================================================================
-- PHASE 2: Update direction values in trades (bullish -> long, bearish -> short)
-- ============================================================================

-- Update existing data
UPDATE trades SET direction = 'long' WHERE direction = 'bullish';
UPDATE trades SET direction = 'short' WHERE direction = 'bearish';

-- Update the constraint
ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_direction;
ALTER TABLE trades ADD CONSTRAINT check_direction
  CHECK (direction IN ('long', 'short'));

-- ============================================================================
-- PHASE 3: Remove unused columns from trades
-- ============================================================================

-- Drop indexes that reference columns we're removing
DROP INDEX IF EXISTS idx_trades_instrument_type;
DROP INDEX IF EXISTS idx_trades_target_mode;
DROP INDEX IF EXISTS idx_trades_exit_settings;

-- Drop the columns
ALTER TABLE trades
  DROP COLUMN IF EXISTS underlying_pnl,
  DROP COLUMN IF EXISTS management_mode,
  DROP COLUMN IF EXISTS exit_order_id,
  DROP COLUMN IF EXISTS target_mode,
  DROP COLUMN IF EXISTS entry_price_mode,
  DROP COLUMN IF EXISTS instrument_type,
  DROP COLUMN IF EXISTS contract_multiplier,
  DROP COLUMN IF EXISTS exit_settings;

-- Drop constraints that reference removed columns
ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_instrument_type;
ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_target_mode;

-- ============================================================================
-- PHASE 4: Update backtest_runs table (also has instrument_type)
-- ============================================================================

-- Remove instrument_type from backtest_runs (can derive from ticker)
ALTER TABLE backtest_runs DROP CONSTRAINT IF EXISTS check_backtest_instrument_type;
ALTER TABLE backtest_runs DROP COLUMN IF EXISTS instrument_type;
