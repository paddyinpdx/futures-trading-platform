-- Migration 006: Drop deprecated alerts table
-- The alerts table has been replaced by trade_alerts and level_alerts

-- Drop indexes first
DROP INDEX IF EXISTS idx_alerts_timestamp;
DROP INDEX IF EXISTS idx_alerts_ticker;
DROP INDEX IF EXISTS idx_alerts_confidence_id;

-- Drop the table
DROP TABLE IF EXISTS alerts;
