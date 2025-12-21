-- Rename replay terminology to simulation
-- Migration 007: Align database naming with "Simulator" feature name

-- Rename table
ALTER TABLE replay_sessions RENAME TO simulation_sessions;

-- Rename columns in trades table
ALTER TABLE trades RENAME COLUMN replay_session_id TO simulation_session_id;
ALTER TABLE trades RENAME COLUMN is_replay TO is_simulation;

-- Update indexes (PostgreSQL automatically renames them, but let's be explicit)
-- The index names will be automatically updated by PostgreSQL

-- Add comments for clarity
COMMENT ON TABLE simulation_sessions IS 'Historical simulation sessions (formerly replay_sessions)';
COMMENT ON COLUMN trades.simulation_session_id IS 'ID of simulation session this trade belongs to';
COMMENT ON COLUMN trades.is_simulation IS 'True if trade was created during simulation (not live)';
