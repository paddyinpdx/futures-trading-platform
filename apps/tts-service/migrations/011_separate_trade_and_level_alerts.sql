-- Migration 011: Separate trade alerts from level alerts
-- Splits the generic 'alerts' table into two specialized tables

-- Trade alerts: Actionable signals that can trigger trades (PBR reversals, future strategies)
CREATE TABLE trade_alerts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Signal identification
    ticker VARCHAR(10) NOT NULL,
    source VARCHAR(50) NOT NULL,  -- 'PBR', 'reversals', future strategy names

    -- Trade signal data
    direction VARCHAR(10) NOT NULL,  -- 'bullish' or 'bearish'
    confidence INTEGER NOT NULL,     -- Raw confidence score (0-100)
    price NUMERIC(10, 2) NOT NULL,   -- Price when signal occurred

    -- Signal qualification (populated after processing)
    confidence_id UUID REFERENCES confidences(id),  -- Links to qualification result

    -- Display/TTS
    message TEXT NOT NULL,
    icons VARCHAR(10),

    -- Metadata
    traded BOOLEAN DEFAULT FALSE     -- Did this trigger a trade?
);

-- Indexes for trade alerts
CREATE INDEX idx_trade_alerts_timestamp ON trade_alerts(created_at DESC);
CREATE INDEX idx_trade_alerts_ticker_time ON trade_alerts(ticker, created_at DESC);
CREATE INDEX idx_trade_alerts_confidence ON trade_alerts(confidence_id);
CREATE INDEX idx_trade_alerts_traded ON trade_alerts(traded, created_at DESC);

COMMENT ON TABLE trade_alerts IS 'Actionable trade signals from indicators (reversals, future strategies)';
COMMENT ON COLUMN trade_alerts.confidence IS 'Raw confidence score before qualification';
COMMENT ON COLUMN trade_alerts.confidence_id IS 'Links to signal qualification result in confidences table';
COMMENT ON COLUMN trade_alerts.traded IS 'Whether this alert triggered a trade (for tracking signal conversion)';


-- Level alerts: Informational alerts about price proximity to key levels
CREATE TABLE level_alerts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Alert identification
    ticker VARCHAR(10) NOT NULL,
    source VARCHAR(50) NOT NULL,  -- 'levels.pine', 'price.pine', etc.

    -- Level proximity data
    level_name VARCHAR(50) NOT NULL,      -- 'vwap', 'poc', 'settlement', etc.
    level_price NUMERIC(10, 2) NOT NULL,  -- Price of the level
    current_price NUMERIC(10, 2) NOT NULL,
    distance NUMERIC(10, 2) NOT NULL,     -- Distance from level in points
    proximity_type VARCHAR(20) NOT NULL,  -- 'near', 'cross', 'above', 'below'

    -- Display/TTS
    message TEXT NOT NULL,
    icons VARCHAR(10)
);

-- Indexes for level alerts
CREATE INDEX idx_level_alerts_timestamp ON level_alerts(created_at DESC);
CREATE INDEX idx_level_alerts_ticker_time ON level_alerts(ticker, created_at DESC);
CREATE INDEX idx_level_alerts_ticker_level ON level_alerts(ticker, level_name, created_at DESC);

COMMENT ON TABLE level_alerts IS 'Informational alerts about price proximity to key levels';
COMMENT ON COLUMN level_alerts.proximity_type IS 'Type of proximity: near (within threshold), cross (crossed level), above/below';
COMMENT ON COLUMN level_alerts.distance IS 'Distance from level in points (positive or negative)';


-- Migrate existing trade signals from alerts table to trade_alerts
-- Only migrate alerts with actual confidence scores (exclude informational alerts like golden/death cross)
INSERT INTO trade_alerts (id, created_at, ticker, source, direction, confidence, price, confidence_id, message, traded)
SELECT
    a.id,
    a.timestamp,
    a.ticker,
    COALESCE(a.source, 'PBR'),
    a.direction,
    c.raw_score,
    a.price,
    a.confidence_id,
    a.message,
    EXISTS(SELECT 1 FROM trades t WHERE t.alert_id = a.id) as traded
FROM alerts a
INNER JOIN confidences c ON a.confidence_id = c.id  -- INNER JOIN ensures we only get alerts with confidence
WHERE a.direction IS NOT NULL
  AND a.price IS NOT NULL
  AND c.raw_score > 0;  -- Only migrate actual trade signals, not informational alerts

-- Note: We don't migrate informational alerts (level proximity) since they were just mixed in
-- The old alerts table will be kept for historical reference but new alerts go to specialized tables

COMMENT ON TABLE alerts IS 'DEPRECATED: Legacy alerts table. New alerts go to trade_alerts or level_alerts.';


-- Update trades table to reference trade_alerts instead of alerts
-- Drop old constraint and add new one
ALTER TABLE trades DROP CONSTRAINT IF EXISTS trades_alert_id_fkey;
ALTER TABLE trades ADD CONSTRAINT trades_alert_id_fkey
    FOREIGN KEY (alert_id) REFERENCES trade_alerts(id) ON DELETE CASCADE;

COMMENT ON COLUMN trades.alert_id IS 'References trade_alerts table (source signal for this trade)';


-- Update confidences table to reference trade_alerts instead of alerts
-- Drop all FK constraints first to avoid circular dependency issues
ALTER TABLE confidences DROP CONSTRAINT IF EXISTS confidences_alert_id_fkey;
ALTER TABLE alerts DROP CONSTRAINT IF EXISTS alerts_confidence_id_fkey;
ALTER TABLE trade_alerts DROP CONSTRAINT IF EXISTS trade_alerts_confidence_id_fkey;

-- Delete orphaned confidences that reference alerts not migrated to trade_alerts
DELETE FROM confidences
WHERE alert_id NOT IN (SELECT id FROM trade_alerts);

-- Add new FK constraint to trade_alerts
ALTER TABLE confidences ADD CONSTRAINT confidences_alert_id_fkey
    FOREIGN KEY (alert_id) REFERENCES trade_alerts(id) ON DELETE CASCADE;

-- Re-add FK from trade_alerts to confidences
ALTER TABLE trade_alerts ADD CONSTRAINT trade_alerts_confidence_id_fkey
    FOREIGN KEY (confidence_id) REFERENCES confidences(id);

COMMENT ON COLUMN confidences.alert_id IS 'References trade_alerts table (source signal for this qualification)';
