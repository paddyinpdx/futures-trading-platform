-- ============================================================================
-- ADD QUANTITY COLUMN TO TRADES TABLE
-- ============================================================================
-- Adds quantity field to track number of contracts/shares per trade.
-- Previously hardcoded as 1, now configurable via trading profile.
-- ============================================================================

-- 1. Add quantity column to trades table
-- Note: pending trades are just trades with status='pending', same table
ALTER TABLE trades
ADD COLUMN IF NOT EXISTS quantity integer DEFAULT 1 NOT NULL;

-- 2. Add comment
COMMENT ON COLUMN trades.quantity IS '[Setup] Number of contracts/shares in this trade';

-- 3. Verify
SELECT column_name, data_type, column_default
FROM information_schema.columns
WHERE table_name = 'trades' AND column_name = 'quantity';
