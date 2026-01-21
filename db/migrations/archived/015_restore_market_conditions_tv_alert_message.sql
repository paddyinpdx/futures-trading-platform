-- Restore tv_alert_message column to market_conditions table
--
-- This column was incorrectly dropped in migration 014. It was intended to store
-- the original TradingView alert message for debugging/traceability, consistent
-- with other tables (trade_alerts, level_alerts, levels, zones, gaps).
-- The column had all NULL values because the INSERT wasn't properly passing the value.

ALTER TABLE market_conditions ADD COLUMN IF NOT EXISTS tv_alert_message TEXT;

COMMENT ON COLUMN market_conditions.tv_alert_message IS 'Original TradingView alert message for debugging/traceability';
