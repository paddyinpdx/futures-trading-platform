-- Migration: Add group_id to backtest_runs
-- Groups parallel backtest runs launched together

SET search_path TO public;

ALTER TABLE backtest_runs ADD COLUMN group_id uuid;

CREATE INDEX idx_backtest_runs_group ON backtest_runs (group_id) WHERE group_id IS NOT NULL;

COMMENT ON COLUMN backtest_runs.group_id IS 'Groups parallel backtest runs launched together';
