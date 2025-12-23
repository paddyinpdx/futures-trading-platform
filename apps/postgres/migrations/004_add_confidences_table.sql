-- Migration 004: Add confidences table for tracking signal qualification
-- This table stores raw indicator scores and qualified scores with full qualification details

CREATE TABLE IF NOT EXISTS confidences (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id UUID NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    raw_score INT NOT NULL CHECK (raw_score >= 0 AND raw_score <= 100),
    qualified_score INT NOT NULL CHECK (qualified_score >= 0 AND qualified_score <= 100),
    qualification_details JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for performance
CREATE INDEX idx_confidences_alert_id ON confidences(alert_id);
CREATE INDEX idx_confidences_scores ON confidences(raw_score, qualified_score);
CREATE INDEX idx_confidences_created_at ON confidences(created_at DESC);
CREATE INDEX idx_confidences_qualification_action ON confidences((qualification_details->>'action'));

-- Add confidence_id columns to existing tables (nullable for migration)
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS confidence_id UUID REFERENCES confidences(id);
ALTER TABLE trades ADD COLUMN IF NOT EXISTS confidence_id UUID REFERENCES confidences(id);

-- Indexes for foreign keys
CREATE INDEX IF NOT EXISTS idx_alerts_confidence_id ON alerts(confidence_id);
CREATE INDEX IF NOT EXISTS idx_trades_confidence_id ON trades(confidence_id);

-- Comments for documentation
COMMENT ON TABLE confidences IS 'Stores raw and qualified confidence scores with full signal qualification details';
COMMENT ON COLUMN confidences.raw_score IS 'Original confidence score from indicator (0-100)';
COMMENT ON COLUMN confidences.qualified_score IS 'Confidence after signal qualification/enrichment (0-100)';
COMMENT ON COLUMN confidences.qualification_details IS 'Full qualification result including tags, support/resistance, skip reasons, etc.';

COMMENT ON COLUMN alerts.confidence_id IS 'Reference to confidence record (replaces direct confidence storage)';
COMMENT ON COLUMN trades.confidence_id IS 'Reference to confidence record (replaces confidence and original_confidence columns)';
