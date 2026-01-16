-- Standardize TV alert message field across all tables
-- Rename existing fields and add missing field to market_conditions

-- Rename raw_message -> tv_alert_message in gaps, levels, zones
ALTER TABLE gaps RENAME COLUMN raw_message TO tv_alert_message;
ALTER TABLE levels RENAME COLUMN raw_message TO tv_alert_message;
ALTER TABLE zones RENAME COLUMN raw_message TO tv_alert_message;

-- Rename message -> tv_alert_message in level_alerts and trade_alerts
ALTER TABLE level_alerts RENAME COLUMN message TO tv_alert_message;
ALTER TABLE trade_alerts RENAME COLUMN message TO tv_alert_message;

-- Add tv_alert_message to market_conditions (was missing)
ALTER TABLE market_conditions ADD COLUMN tv_alert_message TEXT;

-- Add comment for documentation
COMMENT ON COLUMN market_conditions.tv_alert_message IS 'Original TradingView alert message';
