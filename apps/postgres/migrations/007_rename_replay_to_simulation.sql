-- Rename replay terminology to simulator
-- Migration 007: Align database naming with "Simulator" feature name

-- Rename table
ALTER TABLE IF EXISTS replay_sessions RENAME TO simulator_sessions;

-- Rename columns in trades table
ALTER TABLE IF EXISTS trades RENAME COLUMN replay_session_id TO simulator_session_id;
ALTER TABLE IF EXISTS trades RENAME COLUMN is_replay TO is_simulator;

-- Rename indexes
ALTER INDEX IF EXISTS replay_sessions_pkey RENAME TO simulator_sessions_pkey;
ALTER INDEX IF EXISTS idx_replay_sessions_status RENAME TO idx_simulator_sessions_status;
ALTER INDEX IF EXISTS idx_replay_sessions_started RENAME TO idx_simulator_sessions_started;

-- Add comments for clarity
COMMENT ON TABLE simulator_sessions IS 'Historical simulator sessions for backtesting';
COMMENT ON COLUMN trades.simulator_session_id IS 'ID of simulator session this trade belongs to';
COMMENT ON COLUMN trades.is_simulator IS 'True if trade was created during simulation (not live)';
