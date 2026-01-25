-- Migration: Drop results column from backtest_runs
--
-- The results field stored pre-computed stats that duplicated data from the trades table.
-- Stats are now computed on-the-fly from trades via /backtest/runs/{id}/daily-stats endpoint.
-- This ensures a single source of truth (trades table) for all trade statistics.

SET search_path TO public;

ALTER TABLE backtest_runs DROP COLUMN IF EXISTS results;
