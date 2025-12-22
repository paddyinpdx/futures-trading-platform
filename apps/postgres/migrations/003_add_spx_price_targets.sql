-- Migration: Add SPX price-based trade management columns
-- Date: 2024-12-20
-- Description: Adds support for managing trades using SPX price levels instead of option % gains

-- Add new columns for SPX price management
ALTER TABLE trades
  -- Target mode selector (mutually exclusive: spx_price or option_pct)
  ADD COLUMN IF NOT EXISTS target_mode VARCHAR(20) DEFAULT 'option_pct',

  -- SPX price targets (only used when target_mode = 'spx_price')
  ADD COLUMN IF NOT EXISTS spx_profit_target DECIMAL(10,2),  -- e.g., 6050.00 (can be NULL for runner mode)
  ADD COLUMN IF NOT EXISTS spx_stop_loss DECIMAL(10,2),      -- e.g., 6025.00 (required when spx_price mode)

  -- Breakeven mode (independent of target_mode)
  ADD COLUMN IF NOT EXISTS breakeven_mode VARCHAR(20) DEFAULT 'option_pct',
  ADD COLUMN IF NOT EXISTS spx_breakeven_price DECIMAL(10,2);  -- e.g., 6040.00 (only used if breakeven_mode = 'spx_price')

-- Add constraints to ensure valid modes
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'check_target_mode') THEN
    ALTER TABLE trades ADD CONSTRAINT check_target_mode CHECK (target_mode IN ('option_pct', 'spx_price'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'check_breakeven_mode') THEN
    ALTER TABLE trades ADD CONSTRAINT check_breakeven_mode CHECK (breakeven_mode IN ('option_pct', 'spx_price'));
  END IF;
END $$;

-- Create index for efficient filtering by mode and status
CREATE INDEX IF NOT EXISTS idx_trades_target_mode ON trades(target_mode, status);

-- Add column comments for documentation
COMMENT ON COLUMN trades.target_mode IS 'Trade management mode: option_pct (legacy %) or spx_price (price levels)';
COMMENT ON COLUMN trades.spx_profit_target IS 'SPX price profit target (only when target_mode = spx_price)';
COMMENT ON COLUMN trades.spx_stop_loss IS 'SPX price stop loss (only when target_mode = spx_price)';
COMMENT ON COLUMN trades.breakeven_mode IS 'Breakeven calculation mode: option_pct or spx_price';
COMMENT ON COLUMN trades.spx_breakeven_price IS 'SPX price for breakeven lock (only when breakeven_mode = spx_price)';

-- Migration notes:
-- - All existing trades will have target_mode = 'option_pct' (backward compatible)
-- - No data loss - existing profit_target_pct and stop_loss_pct values remain valid
-- - SPX price columns will be NULL for all existing trades
-- - Application logic enforces mutual exclusivity between modes
