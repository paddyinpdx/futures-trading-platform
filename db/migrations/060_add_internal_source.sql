-- Migration 060: Add internal_source column to trade_alerts
-- Tracks alerts generated internally (not from TradingView)

ALTER TABLE trade_alerts
ADD COLUMN internal_source varchar(50);

-- Index for filtering by internal source
CREATE INDEX idx_trade_alerts_internal_source ON trade_alerts(internal_source)
    WHERE internal_source IS NOT NULL;

-- Comments for documentation
COMMENT ON COLUMN trade_alerts.internal_source IS 'For internally generated alerts: prior_rth_low_high_scalp (HLS), etc. NULL = from TradingView';
