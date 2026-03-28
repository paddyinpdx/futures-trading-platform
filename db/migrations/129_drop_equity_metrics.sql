-- Drop equity_metrics column from backtest_runs
-- The equity curve feature was removed; this column held ~275 MB of JSONB data.
SET search_path TO public;

ALTER TABLE backtest_runs DROP COLUMN IF EXISTS equity_metrics;
