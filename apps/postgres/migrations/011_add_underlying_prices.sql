-- Migration 011: Add underlying_prices table
-- Centralized storage for all underlying price updates from TradingView and Schwab

CREATE TABLE IF NOT EXISTS underlying_prices (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    ticker VARCHAR(20) NOT NULL,
    price NUMERIC(10, 2) NOT NULL,
    timeframe VARCHAR(10),  -- e.g., "30S", "1m", null for Schwab
    source VARCHAR(20) NOT NULL,  -- "TV" or "Schwab"

    -- Indexes for common queries
    CONSTRAINT underlying_prices_ticker_timestamp_unique UNIQUE (ticker, timestamp, source)
);

-- Index for time-series queries
CREATE INDEX IF NOT EXISTS idx_underlying_prices_ticker_time
    ON underlying_prices (ticker, timestamp DESC);

-- Index for latest price lookups
CREATE INDEX IF NOT EXISTS idx_underlying_prices_latest
    ON underlying_prices (ticker, source, timestamp DESC);

COMMENT ON TABLE underlying_prices IS 'Real-time underlying price updates from TradingView alerts and Schwab API';
COMMENT ON COLUMN underlying_prices.ticker IS 'Ticker symbol (MES1!, MNQ1!, SPX, etc.)';
COMMENT ON COLUMN underlying_prices.timeframe IS 'Chart timeframe from TradingView (e.g., 30S, 1m) or NULL for Schwab';
COMMENT ON COLUMN underlying_prices.source IS 'Price source: TV (TradingView) or Schwab';
