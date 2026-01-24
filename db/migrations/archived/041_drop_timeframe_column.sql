-- Migration: Cleanup unused tables and columns
-- Date: 2026-01-16
-- Description:
--   1. Drop timeframe column - was for TV-PRICE alerts (removed)
--   2. Drop simulator_sessions table - legacy feature never fully implemented

SET search_path TO public;

-- Drop the timeframe column (was for TradingView price alerts)
ALTER TABLE underlying_prices DROP COLUMN IF EXISTS timeframe;

-- Drop simulator_sessions table (legacy, never used)
DROP TABLE IF EXISTS simulator_sessions CASCADE;
