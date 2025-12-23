-- Migration: Add conditions table for reversal setup tracking

CREATE TABLE IF NOT EXISTS conditions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ticker VARCHAR(20) NOT NULL,
    setup_direction VARCHAR(20) NOT NULL,  -- 'Fade Longs' or 'Fade Shorts'
    score DECIMAL(4,1) NOT NULL,           -- 1.0 to 10.0
    quality VARCHAR(20) NOT NULL,           -- 'PRIME', 'Developing', 'Not Ready'
    momentum_state VARCHAR(20),             -- 'Bull Accel', 'Bull Decel', etc.
    extension_state VARCHAR(20),            -- 'ExtremeBull', 'Bullish', 'Normal', etc.
    adx_exhausted BOOLEAN DEFAULT false,
    is_choppy BOOLEAN DEFAULT false,
    atr_percentile INT,                     -- 0-100
    raw_message TEXT,

    CONSTRAINT check_setup_direction CHECK (setup_direction IN ('Fade Longs', 'Fade Shorts', 'Neutral')),
    CONSTRAINT check_quality CHECK (quality IN ('PRIME', 'Developing', 'Not Ready')),
    CONSTRAINT check_score CHECK (score >= 1.0 AND score <= 10.0)
);

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_conditions_ticker_time ON conditions (ticker, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_conditions_quality ON conditions (quality, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_conditions_score ON conditions (score DESC, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_conditions_setup ON conditions (setup_direction, quality, timestamp DESC);
