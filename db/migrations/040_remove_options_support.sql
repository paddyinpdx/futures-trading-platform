-- Migration: Remove Options Support
-- Description: Removes all options trading infrastructure, keeping only futures and stocks
-- Supported instruments after this migration: MES1, MNQ1, SPY, QQQ

SET search_path TO public;

-- ============================================================================
-- PHASE 1: Drop option_quotes table entirely
-- ============================================================================

DROP TABLE IF EXISTS option_quotes CASCADE;

-- ============================================================================
-- PHASE 2: Remove option-specific columns from trades table
-- ============================================================================

-- Option-specific fields
ALTER TABLE trades DROP COLUMN IF EXISTS option_type;
ALTER TABLE trades DROP COLUMN IF EXISTS strike;
ALTER TABLE trades DROP COLUMN IF EXISTS entry_option_price;
ALTER TABLE trades DROP COLUMN IF EXISTS exit_option_price;
ALTER TABLE trades DROP COLUMN IF EXISTS option_symbol;
ALTER TABLE trades DROP COLUMN IF EXISTS stop_loss_option_price;
ALTER TABLE trades DROP COLUMN IF EXISTS profit_target_option_price;

-- Greeks fields (options only)
ALTER TABLE trades DROP COLUMN IF EXISTS entry_delta;
ALTER TABLE trades DROP COLUMN IF EXISTS entry_time_value;
ALTER TABLE trades DROP COLUMN IF EXISTS entry_iv;
ALTER TABLE trades DROP COLUMN IF EXISTS entry_gamma;
ALTER TABLE trades DROP COLUMN IF EXISTS exit_iv;
ALTER TABLE trades DROP COLUMN IF EXISTS exit_gamma;

-- Quote source metadata (options only)
ALTER TABLE trades DROP COLUMN IF EXISTS entry_quote_source;
ALTER TABLE trades DROP COLUMN IF EXISTS exit_quote_source;

-- ============================================================================
-- PHASE 3: Drop option-specific constraints
-- ============================================================================

ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_option_fields_for_options;
ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_target_mode;
ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_breakeven_mode;
ALTER TABLE trades DROP CONSTRAINT IF EXISTS check_instrument_type;

-- ============================================================================
-- PHASE 4: Rename SPX-specific columns to generic price columns
-- ============================================================================

ALTER TABLE trades RENAME COLUMN spx_profit_target TO price_profit_target;
ALTER TABLE trades RENAME COLUMN spx_stop_loss TO price_stop_loss;
ALTER TABLE trades RENAME COLUMN spx_breakeven_price TO price_breakeven;

-- ============================================================================
-- PHASE 5: Update target_mode and breakeven_mode values and defaults
-- ============================================================================

-- Change option_pct to price_pct (percentage-based still valid for futures/stocks)
UPDATE trades SET target_mode = 'price_pct' WHERE target_mode = 'option_pct';
UPDATE trades SET breakeven_mode = 'price_pct' WHERE breakeven_mode = 'option_pct';

-- Rename spx_price to price_level for consistency with renamed columns
UPDATE trades SET target_mode = 'price_level' WHERE target_mode = 'spx_price';
UPDATE trades SET breakeven_mode = 'price_level' WHERE breakeven_mode = 'spx_price';

-- Update default values from option_pct to price_pct
ALTER TABLE trades ALTER COLUMN target_mode SET DEFAULT 'price_pct';
ALTER TABLE trades ALTER COLUMN breakeven_mode SET DEFAULT 'price_pct';

-- ============================================================================
-- PHASE 6: Update instrument_type - remove 'option', set new default
-- ============================================================================

-- Delete any option trades (backtest data only)
DELETE FROM trades WHERE instrument_type = 'option';

-- Update default
ALTER TABLE trades ALTER COLUMN instrument_type SET DEFAULT 'future';

-- Add new constraint without 'option'
ALTER TABLE trades ADD CONSTRAINT check_instrument_type
  CHECK (instrument_type IN ('stock', 'future'));

-- ============================================================================
-- PHASE 7: Add constraints for target_mode and breakeven_mode
-- ============================================================================

-- target_mode: price_pct (percentage of gain) or price_level (absolute price)
ALTER TABLE trades ADD CONSTRAINT check_target_mode
  CHECK (target_mode IN ('price_pct', 'price_level'));

-- breakeven_mode: price_pct (percentage) or price_level (absolute price)
ALTER TABLE trades ADD CONSTRAINT check_breakeven_mode
  CHECK (breakeven_mode IN ('price_pct', 'price_level'));

-- ============================================================================
-- PHASE 8: Update backtest_runs table
-- ============================================================================

-- Update default instrument_type
ALTER TABLE backtest_runs ALTER COLUMN instrument_type SET DEFAULT 'future';

-- Drop and recreate constraint without 'option'
ALTER TABLE backtest_runs DROP CONSTRAINT IF EXISTS check_backtest_instrument_type;
ALTER TABLE backtest_runs ADD CONSTRAINT check_backtest_instrument_type
  CHECK (instrument_type IN ('stock', 'future'));

-- Update any existing option backtest runs
UPDATE backtest_runs SET instrument_type = 'future' WHERE instrument_type = 'option';

-- ============================================================================
-- PHASE 9: Update column comments
-- ============================================================================

COMMENT ON COLUMN trades.target_mode IS '[Exit Config] Target calculation: price_pct (percentage) or price_level (absolute)';
COMMENT ON COLUMN trades.price_profit_target IS '[Exit Config] Price level for profit target (when target_mode=price_level)';
COMMENT ON COLUMN trades.price_stop_loss IS '[Exit Config] Price level for stop loss (when target_mode=price_level)';
COMMENT ON COLUMN trades.breakeven_mode IS '[Exit Config] Breakeven calculation: price_pct or price_level';
COMMENT ON COLUMN trades.price_breakeven IS '[Exit Config] Price level for breakeven lock (when breakeven_mode=price_level)';
COMMENT ON COLUMN trades.instrument_type IS '[Setup] Instrument type: stock or future';
COMMENT ON COLUMN trades.contract_multiplier IS '[Setup] Contract multiplier for P&L (MES=5, MNQ=2, stocks=1)';
COMMENT ON COLUMN trades.direction IS 'Market direction: bullish (long) or bearish (short)';
COMMENT ON COLUMN trades.profit_target_pct IS '[Exit Config] Profit target as percentage gain';
COMMENT ON COLUMN trades.stop_loss_pct IS '[Exit Config] Stop loss as percentage loss';
COMMENT ON COLUMN trades.price_source IS '[Execution] Price source: live or simulated';
COMMENT ON COLUMN trades.entry_price_mode IS '[Entry] Order type: market or limit';
