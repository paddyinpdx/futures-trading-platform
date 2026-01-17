-- Migration: Add data_availability column to backtest_runs
-- Purpose: Store DA check results with backtest runs for frontend rehydration
SET search_path TO public;

-- Add data_availability JSONB column
ALTER TABLE backtest_runs ADD COLUMN IF NOT EXISTS data_availability jsonb;

-- Add profile_name column if it doesn't exist (for rehydration)
-- Note: profile_name may already exist, using IF NOT EXISTS pattern
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'backtest_runs' AND column_name = 'profile_name'
    ) THEN
        ALTER TABLE backtest_runs ADD COLUMN profile_name varchar(100);
    END IF;
END $$;

COMMENT ON COLUMN backtest_runs.data_availability IS 'Data availability check results (DA) stored as JSONB for frontend rehydration';
