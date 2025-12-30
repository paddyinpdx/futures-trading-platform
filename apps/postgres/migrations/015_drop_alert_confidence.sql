-- Migration 015: Drop redundant confidence column from alerts table
-- The confidence field is redundant since we now use confidence_id to reference
-- the confidences table which has raw_score and qualified_score

-- Drop the confidence column
ALTER TABLE alerts DROP COLUMN IF EXISTS confidence;

-- Add comment for documentation
COMMENT ON TABLE alerts IS 'Alert records from TradingView. Confidence data is stored in the confidences table via confidence_id.';

SELECT 'Dropped confidence column from alerts table' as action;
