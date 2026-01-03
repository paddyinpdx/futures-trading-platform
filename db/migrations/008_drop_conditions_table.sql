-- Migration 008: Drop legacy conditions table
-- This table was used by old conditions.pine indicator (legacy COND format)
-- Current conditions-0dte indicator uses market_conditions table instead
-- Last record: Dec 31, 2025

-- Drop indexes first
DROP INDEX IF EXISTS idx_conditions_quality;
DROP INDEX IF EXISTS idx_conditions_score;
DROP INDEX IF EXISTS idx_conditions_setup;
DROP INDEX IF EXISTS idx_conditions_ticker_time;

-- Drop the table
DROP TABLE IF EXISTS conditions;
