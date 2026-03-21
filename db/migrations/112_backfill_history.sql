-- 112_backfill_history.sql
-- Track CSV backfill history for backtest data alignment validation.
-- The backtester checks this before running to warn if backfill data
-- is stale (predates a rollover) or doesn't cover the requested date range.

SET search_path TO public;

CREATE TABLE backfill_history (
    id serial PRIMARY KEY,
    ticker text NOT NULL,
    source text NOT NULL,               -- 'KDL', 'VPL', 'RVW', 'MA', '2DVW', 'zones', 'trade_alerts'
    data_range_start date NOT NULL,     -- earliest date in the CSV
    data_range_end date NOT NULL,       -- latest date in the CSV
    backfilled_at timestamptz DEFAULT now(),
    row_count int,
    notes text
);

CREATE INDEX idx_backfill_history_ticker_source ON backfill_history (ticker, source);
