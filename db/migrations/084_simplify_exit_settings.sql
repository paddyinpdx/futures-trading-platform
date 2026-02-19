-- Migration 084: Simplify exit settings
-- Replaces breakeven/trailing/scale-out with unified take profit + tighter stop
--
-- Changes:
--   - Add tighter_stop_triggered column
--   - Drop breakeven_triggered and runner_breakeven_triggered columns

SET search_path TO public;

-- Add new column
ALTER TABLE trades ADD COLUMN tighter_stop_triggered boolean DEFAULT false NOT NULL;

-- Drop old columns
ALTER TABLE trades DROP COLUMN breakeven_triggered;
ALTER TABLE trades DROP COLUMN runner_breakeven_triggered;
