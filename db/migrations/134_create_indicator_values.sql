-- Create indicator_values table for precomputed indicator data (BB %B, SMA, etc.)
SET search_path TO public;

CREATE TABLE indicator_values (
    ticker      TEXT NOT NULL,
    indicator   TEXT NOT NULL,
    ts          TIMESTAMPTZ NOT NULL,
    value       NUMERIC(10,4) NOT NULL,
    PRIMARY KEY (ticker, indicator, ts)
);

CREATE INDEX idx_indicator_values_lookup
    ON indicator_values (ticker, indicator, ts DESC);

COMMENT ON TABLE indicator_values IS 'Precomputed indicator values (BB %B, SMA, etc.) for fast backtest lookups';
COMMENT ON COLUMN indicator_values.indicator IS 'Indicator key encoding config, e.g. bb_pctb_5m_20_2 = BB %B on 5m candles, period 20, 2 stddev';
