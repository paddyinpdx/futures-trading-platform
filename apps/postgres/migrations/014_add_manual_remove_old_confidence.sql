-- Migration 014: Add manual field and remove deprecated confidence columns
-- Adds manual boolean to track user-opened trades vs alert-triggered trades
-- Removes confidence and original_confidence in favor of confidence_id

-- Add manual field (default false for existing trades)
ALTER TABLE trades ADD COLUMN manual boolean DEFAULT false;

-- Set manual=true for trades where confidence_id is NULL (user manually opened them)
UPDATE trades SET manual = true WHERE confidence_id IS NULL;

-- Drop the old confidence columns
ALTER TABLE trades DROP COLUMN IF EXISTS confidence;
ALTER TABLE trades DROP COLUMN IF EXISTS original_confidence;

-- Add comment for documentation
COMMENT ON COLUMN trades.manual IS 'True if trade was manually opened by user, false if triggered by alert';

-- Display summary
SELECT 'Added manual column' as action, COUNT(*) as total_trades,
       COUNT(*) FILTER (WHERE manual = true) as manual_trades
FROM trades;

SELECT 'Dropped confidence and original_confidence columns' as action;
