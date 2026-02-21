-- Migration 088: Add summary JSONB column to backtest_runs
-- Persists computed backtest summary (daily_results, stats, breakdowns)
-- so page loads don't require re-fetching stats per day.

SET search_path TO public;

ALTER TABLE backtest_runs ADD COLUMN IF NOT EXISTS summary jsonb;

COMMENT ON COLUMN backtest_runs.summary IS 'Computed backtest summary (daily_results, stats, breakdowns) persisted at completion';
