-- Migration 009: Rename timestamp columns to created_at for consistency
-- Affects: levels, market_conditions, underlying_prices, zones
-- Rationale: "timestamp" is a reserved word requiring quoting; created_at is clearer

-- levels table
ALTER TABLE levels RENAME COLUMN "timestamp" TO created_at;

-- market_conditions table
ALTER TABLE market_conditions RENAME COLUMN "timestamp" TO created_at;

-- underlying_prices table
ALTER TABLE underlying_prices RENAME COLUMN "timestamp" TO created_at;

-- zones table
ALTER TABLE zones RENAME COLUMN "timestamp" TO created_at;

-- Update indexes for levels
DROP INDEX IF EXISTS idx_levels_lookup;
CREATE INDEX idx_levels_lookup ON levels (ticker, name, created_at DESC);

-- Update indexes for market_conditions
DROP INDEX IF EXISTS idx_market_conditions_momentum;
CREATE INDEX idx_market_conditions_momentum ON market_conditions (momentum_state, created_at DESC) WHERE momentum_state IS NOT NULL;

DROP INDEX IF EXISTS idx_market_conditions_opinion;
CREATE INDEX idx_market_conditions_opinion ON market_conditions (opinion_score DESC, created_at DESC);

DROP INDEX IF EXISTS idx_market_conditions_ticker_time;
CREATE INDEX idx_market_conditions_ticker_time ON market_conditions (ticker, created_at DESC);

-- Update indexes for underlying_prices
DROP INDEX IF EXISTS idx_underlying_prices_latest;
CREATE INDEX idx_underlying_prices_latest ON underlying_prices (ticker, source, created_at DESC);

DROP INDEX IF EXISTS idx_underlying_prices_ticker_time;
CREATE INDEX idx_underlying_prices_ticker_time ON underlying_prices (ticker, created_at DESC);

-- Update unique constraint on underlying_prices
ALTER TABLE underlying_prices DROP CONSTRAINT underlying_prices_ticker_timestamp_unique;
ALTER TABLE underlying_prices ADD CONSTRAINT underlying_prices_ticker_created_at_unique
    UNIQUE (ticker, created_at, source);

-- Update indexes for zones
DROP INDEX IF EXISTS idx_zones_lookup;
CREATE INDEX idx_zones_lookup ON zones (ticker, name, created_at DESC);
