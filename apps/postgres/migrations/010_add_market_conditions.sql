-- Migration 010: Add Market Conditions Table
-- Part of Phase 4: Conditions & Signal Qualification Implementation
--
-- Stores real-time market condition assessments from the conditions-0dte indicator
-- for use in signal qualification and analysis.

CREATE TABLE IF NOT EXISTS market_conditions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticker VARCHAR(10) NOT NULL,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Opinion (indicator's composite assessment)
    opinion_score DECIMAL(5,2) NOT NULL,  -- 1.0-10.0 composite score
    CONSTRAINT check_opinion_score CHECK (opinion_score >= 1.0 AND opinion_score <= 10.0),

    -- Raw measurements from indicator
    overextension DECIMAL(5,2),           -- EMA distance in ATR units
    momentum_state VARCHAR(20),           -- BullAccel, BullDecel, BearAccel, BearDecel
    volatility_percentile INTEGER,        -- 0-100 ATR percentile
    CONSTRAINT check_volatility_percentile CHECK (volatility_percentile >= 0 AND volatility_percentile <= 100),
    price_deviation DECIMAL(5,2),         -- Price vs fast EMA in ATR units

    -- Additional 0DTE metrics
    volume_surge BOOLEAN DEFAULT false,   -- Volume above average threshold
    price_structure VARCHAR(20),          -- TrendingUp, TrendingDn, Ranging
    time_multiplier DECIMAL(3,2),         -- Time-of-day multiplier (0.5-1.3)
    session_progress INTEGER,             -- 0-100% through session

    -- Source tracking
    source VARCHAR(50) DEFAULT 'conditions-0dte',
    version VARCHAR(20)
);

-- Indexes for efficient lookups
CREATE INDEX IF NOT EXISTS idx_market_conditions_ticker_time ON market_conditions (ticker, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_market_conditions_opinion ON market_conditions (opinion_score DESC, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_market_conditions_momentum ON market_conditions (momentum_state, timestamp DESC) WHERE momentum_state IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_market_conditions_ticker_latest ON market_conditions (ticker, id DESC);

-- Add constraint for valid momentum states (using DO block for idempotency)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'check_momentum_state' AND conrelid = 'market_conditions'::regclass
    ) THEN
        ALTER TABLE market_conditions ADD CONSTRAINT check_momentum_state
            CHECK (momentum_state IN ('BullAccel', 'BullDecel', 'BearAccel', 'BearDecel') OR momentum_state IS NULL);
    END IF;
END $$;

-- Migration confirmation
DO $$
BEGIN
    RAISE NOTICE 'Migration 010: Market conditions table created successfully';
END $$;
