-- Migration: Drop simulator feature
-- The simulator (historical data replay) feature is being removed.
-- This drops the simulator_sessions table.

SET search_path TO public;

DROP TABLE IF EXISTS simulator_sessions;
