-- Migration 008: Add pending order support for limit orders
-- Adds fields to track limit orders and pending positions

ALTER TABLE trades
ADD COLUMN IF NOT EXISTS entry_price_mode VARCHAR(20) DEFAULT 'market',
ADD COLUMN IF NOT EXISTS limit_price NUMERIC(10,2);

-- Update status constraint to allow 'pending'
-- First drop existing check constraint if it exists
ALTER TABLE trades DROP CONSTRAINT IF EXISTS trades_status_check;

-- Add new constraint with 'pending' status
ALTER TABLE trades ADD CONSTRAINT trades_status_check 
CHECK (status IN ('open', 'closed', 'pending'));

COMMENT ON COLUMN trades.entry_price_mode IS 'How order should be triggered: market (immediate), limit_spx (wait for SPX price), limit_option (wait for option price)';
COMMENT ON COLUMN trades.limit_price IS 'For limit orders: the SPX or option price to wait for before opening';
