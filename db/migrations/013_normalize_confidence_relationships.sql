-- Normalize confidence relationships across tables
--
-- Changes:
-- 1. Remove trade_alerts.confidence (redundant with trade_alert_confidences.raw_score)
-- 2. Remove trade_alerts.confidence_id (redundant - use trade_alert_confidences.alert_id)
-- 3. Remove trades.alert_id (get via confidence record)
-- 4. Rename trades.confidence_id -> trade_alert_confidence_id
--
-- For manual trades: trade_alert_confidence_id = NULL (manual flag indicates user-initiated)

-- Step 1: Backfill missing confidence records for trades that have alert_id but no confidence_id
-- This ensures we don't lose the alert linkage when we remove trades.alert_id
INSERT INTO trade_alert_confidences (alert_id, raw_score, qualified_score, qualification_details)
SELECT DISTINCT
    t.alert_id,
    COALESCE(a.confidence, 50),  -- Use alert's confidence or default to 50
    COALESCE(a.confidence, 50),  -- No qualification was performed, so same as raw
    '{"action": "trade", "reason": "backfilled - no original qualification record"}'::jsonb
FROM trades t
JOIN trade_alerts a ON t.alert_id = a.id
WHERE t.alert_id IS NOT NULL
  AND t.confidence_id IS NULL
  AND NOT EXISTS (
      SELECT 1 FROM trade_alert_confidences c WHERE c.alert_id = t.alert_id
  );

-- Step 2: Update trades to link to the newly created confidence records
UPDATE trades t
SET confidence_id = c.id
FROM trade_alert_confidences c
WHERE t.alert_id = c.alert_id
  AND t.confidence_id IS NULL
  AND t.alert_id IS NOT NULL;

-- Step 3: Rename trades.confidence_id to trade_alert_confidence_id
ALTER TABLE trades RENAME COLUMN confidence_id TO trade_alert_confidence_id;

-- Step 4: Drop the alert_id foreign key and column from trades
ALTER TABLE trades DROP CONSTRAINT IF EXISTS trades_alert_id_fkey;
ALTER TABLE trades DROP COLUMN alert_id;

-- Step 5: Drop the confidence_id foreign key and column from trade_alerts
ALTER TABLE trade_alerts DROP CONSTRAINT IF EXISTS trade_alerts_confidence_id_fkey;
ALTER TABLE trade_alerts DROP COLUMN confidence_id;

-- Step 6: Drop the confidence column from trade_alerts (redundant with raw_score)
ALTER TABLE trade_alerts DROP COLUMN confidence;

-- Step 7: Update index name to match new column name
DROP INDEX IF EXISTS idx_trades_confidence_id;
CREATE INDEX idx_trades_confidence_id ON trades (trade_alert_confidence_id);

-- Step 8: Add/update comments for clarity
COMMENT ON COLUMN trades.trade_alert_confidence_id IS 'FK to trade_alert_confidences - NULL for manual trades (check manual flag)';
COMMENT ON COLUMN trade_alert_confidences.raw_score IS 'Original confidence score from TradingView indicator (0-100)';
COMMENT ON COLUMN trade_alert_confidences.qualified_score IS 'Confidence after signal qualification/enrichment (0-100) - used for trade decisions';
