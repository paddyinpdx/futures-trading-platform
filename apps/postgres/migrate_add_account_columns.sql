-- Migration: Add multi-account support to trades table
-- Date: 2025-12-19
-- Description: Adds schwab_account and price_source columns for multi-account trading

-- Add schwab_account column (nullable initially for backfill)
ALTER TABLE trades
ADD COLUMN IF NOT EXISTS schwab_account VARCHAR(50);

-- Add price_source column (missing from init.sql but used in code)
ALTER TABLE trades
ADD COLUMN IF NOT EXISTS price_source VARCHAR(20) DEFAULT 'simulated';

-- Create index for efficient account filtering
CREATE INDEX IF NOT EXISTS idx_trades_account
ON trades (schwab_account, status);

-- Backfill existing trades with 'Demo' account
-- Set price_source based on is_live flag
UPDATE trades
SET schwab_account = 'Demo',
    price_source = CASE
        WHEN is_live = true THEN 'live'
        ELSE 'simulated'
    END
WHERE schwab_account IS NULL;

-- Make schwab_account NOT NULL after backfill
ALTER TABLE trades
ALTER COLUMN schwab_account SET NOT NULL;

-- Add column comments for documentation
COMMENT ON COLUMN trades.schwab_account IS 'Account name (Demo/Brokerage/Roth IRA) used for this trade';
COMMENT ON COLUMN trades.price_source IS 'Source of option pricing data: live (Schwab API) or simulated';
