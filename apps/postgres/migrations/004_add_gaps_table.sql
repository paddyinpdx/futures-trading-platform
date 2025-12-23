-- Migration: Add gaps table for tracking daily gap status
-- This table stores information about price gaps at market open

CREATE TABLE IF NOT EXISTS gaps (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticker VARCHAR(20) NOT NULL,
    distance DECIMAL(10,2) NOT NULL,  -- Gap size in points (always positive)
    direction VARCHAR(10) NOT NULL,    -- 'up' or 'down'
    fill_price DECIMAL(10,2) NOT NULL, -- Price where gap will be filled
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    filled_at TIMESTAMP WITH TIME ZONE,  -- NULL if gap hasn't filled yet
    CONSTRAINT check_direction CHECK (direction IN ('up', 'down'))
);

-- Index for finding active gaps
CREATE INDEX idx_gaps_active ON gaps(ticker, filled_at) WHERE filled_at IS NULL;

-- Index for historical gap queries
CREATE INDEX idx_gaps_ticker_time ON gaps(ticker, created_at DESC);
