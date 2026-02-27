-- Migration: Create daily_closes table for pre-computed daily close prices
-- Purpose: Eliminate expensive 300-day aggregation query in _load_daily_closes
-- (was scanning 2.5M ticks with AT TIME ZONE, taking ~1.4s per backtest day)

SET search_path TO public;

CREATE TABLE daily_closes (
    id SERIAL PRIMARY KEY,
    ticker VARCHAR(20) NOT NULL,
    trading_date DATE NOT NULL,
    close_price NUMERIC(10,2) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (ticker, trading_date)
);

CREATE INDEX idx_daily_closes_ticker_date ON daily_closes (ticker, trading_date);

-- Populate from existing price data (ET timezone for market close bucketing)
INSERT INTO daily_closes (ticker, trading_date, close_price)
SELECT
    ticker,
    DATE(created_at AT TIME ZONE 'US/Eastern') as trading_date,
    (ARRAY_AGG(price ORDER BY created_at DESC))[1] as close_price
FROM prices
WHERE source IN ('IBKR', 'SCHWAB', 'DATABENTO')
  AND (created_at AT TIME ZONE 'US/Eastern')::time <= '16:00:00'
GROUP BY ticker, DATE(created_at AT TIME ZONE 'US/Eastern')
ON CONFLICT (ticker, trading_date) DO NOTHING;
