-- Add equity_metrics JSONB column to backtest_runs
-- Stores per-day equity curve and summary metrics (max profit, max drawdown)
SET search_path TO public;

ALTER TABLE backtest_runs ADD COLUMN equity_metrics jsonb;
