-- Migration: 039_simplify_backtest_runs.sql
-- Description: Remove name and profile_name columns from backtest_runs
--
-- These columns are meaningless because:
-- - name: A user-friendly label that serves no purpose
-- - profile_name: The profile can change after the backtest, making this stale
--
-- The config_snapshot column is the single source of truth for what
-- configuration was used for a backtest run.

SET search_path TO public;

-- Drop the index on profile_name first
DROP INDEX IF EXISTS idx_backtest_runs_profile;

-- Drop the foreign key constraint
ALTER TABLE backtest_runs DROP CONSTRAINT IF EXISTS backtest_runs_profile_name_fkey;

-- Drop the columns
ALTER TABLE backtest_runs DROP COLUMN IF EXISTS name;
ALTER TABLE backtest_runs DROP COLUMN IF EXISTS profile_name;
