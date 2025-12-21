-- Migration: Add indicator versioning for CSV ingestion
-- Description: Adds indicator_version and indicator_settings columns to alerts table
--              to support historical signal ingestion from TradingView

-- Add new columns
ALTER TABLE alerts
  ADD COLUMN IF NOT EXISTS indicator_version VARCHAR(50),
  ADD COLUMN IF NOT EXISTS indicator_settings JSONB;

-- Create unique index for deduplication
-- Signals are unique by: timestamp + ticker + version
-- Note: Same signal at same time with same version = duplicate (even if settings differ)
-- Must be a full index (not partial) to work with ON CONFLICT
CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_csv_dedup
ON alerts (timestamp, ticker, indicator_version);

-- Index for querying by version
CREATE INDEX IF NOT EXISTS idx_alerts_indicator_version
ON alerts (indicator_version, timestamp DESC);

-- Index for querying by settings (GIN index for JSONB)
CREATE INDEX IF NOT EXISTS idx_alerts_indicator_settings
ON alerts USING GIN (indicator_settings)
WHERE indicator_settings IS NOT NULL;

-- Comments
COMMENT ON COLUMN alerts.indicator_version IS 'Version of indicator that generated this signal (e.g., reversals_v1.2)';
COMMENT ON COLUMN alerts.indicator_settings IS 'JSON object containing all indicator input parameters at time of signal generation';
