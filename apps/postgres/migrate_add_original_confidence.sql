-- Migration: Add original_confidence column to trades table
-- Run this against your existing database to add confidence tracking

-- Add original_confidence column
ALTER TABLE trades
ADD COLUMN IF NOT EXISTS original_confidence INT;

-- For existing trades, copy current confidence as original
-- (This is a best-effort backfill - actual original values are not recoverable)
UPDATE trades
SET original_confidence = confidence
WHERE original_confidence IS NULL;

-- Verify
SELECT
    COUNT(*) as total_trades,
    COUNT(original_confidence) as trades_with_original,
    COUNT(CASE WHEN original_confidence != confidence THEN 1 END) as trades_with_qualification
FROM trades;
