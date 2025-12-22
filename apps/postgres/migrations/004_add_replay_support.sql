-- Migration: Add Simulator Mode Support
-- Date: 2024-12-20
-- Description: Adds support for simulator mode for historical backtesting

-- Add simulator tracking columns to trades table
ALTER TABLE trades
  ADD COLUMN IF NOT EXISTS simulator_session_id UUID DEFAULT NULL,
  ADD COLUMN IF NOT EXISTS is_simulator BOOLEAN DEFAULT FALSE;

-- Create indexes for efficient simulator trade queries
CREATE INDEX IF NOT EXISTS idx_trades_simulator_session ON trades(simulator_session_id);
CREATE INDEX IF NOT EXISTS idx_trades_real ON trades(is_simulator) WHERE is_simulator = FALSE;

-- Create simulator_sessions table to track simulator sessions
CREATE TABLE IF NOT EXISTS simulator_sessions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ,

  -- Simulator time range
  start_time TIMESTAMPTZ NOT NULL,
  end_time TIMESTAMPTZ NOT NULL,

  -- Playback settings
  speed DECIMAL(4,1) NOT NULL DEFAULT 1.0,

  -- Session state
  status VARCHAR(20) NOT NULL DEFAULT 'running', -- running, paused, stopped, completed, error
  current_replay_time TIMESTAMPTZ,

  -- Progress tracking
  total_events INT,
  processed_events INT,

  -- Metadata
  metadata JSONB,
  error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_simulator_sessions_status ON simulator_sessions(status);
CREATE INDEX IF NOT EXISTS idx_simulator_sessions_started ON simulator_sessions(started_at DESC);

-- Add column comments for documentation
COMMENT ON COLUMN trades.simulator_session_id IS 'Links trade to a simulator session (NULL for real trades)';
COMMENT ON COLUMN trades.is_simulator IS 'True if trade was created during simulator mode';
COMMENT ON TABLE simulator_sessions IS 'Historical simulator sessions for backtesting';

-- Migration notes:
-- - All existing trades will have simulator_session_id = NULL and is_simulator = FALSE (real trades)
-- - Simulator trades can be filtered out with WHERE is_simulator = FALSE or WHERE simulator_session_id IS NULL
-- - Simulator sessions track progress and can be resumed or analyzed later
