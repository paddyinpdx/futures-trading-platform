-- Option prices for SPX 0DTE research (BBREV validation)
-- Stores OHLCV bars from Databento OPRA.PILLAR, downsampled to 5s
SET search_path TO public;

CREATE TABLE option_prices (
    ts          TIMESTAMPTZ NOT NULL,
    symbol      TEXT NOT NULL,
    open        NUMERIC(10,2),
    high        NUMERIC(10,2),
    low         NUMERIC(10,2),
    close       NUMERIC(10,2) NOT NULL,
    volume      INTEGER,
    PRIMARY KEY (symbol, ts)
);

CREATE INDEX idx_option_prices_ts ON option_prices (ts DESC);
