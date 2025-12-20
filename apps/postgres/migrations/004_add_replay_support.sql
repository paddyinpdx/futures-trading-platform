-- Migration: Add Replay Mode Support
-- Date: 2024-12-20
-- Description: Adds support for replay mode to replay historical trading sessions

-- Add replay tracking columns to trades table
ALTER TABLE trades
  ADD COLUMN IF NOT EXISTS replay_session_id UUID DEFAULT NULL,
  ADD COLUMN IF NOT EXISTS is_replay BOOLEAN DEFAULT FALSE;

-- Create indexes for efficient replay trade queries
CREATE INDEX IF NOT EXISTS idx_trades_replay_session ON trades(replay_session_id);
CREATE INDEX IF NOT EXISTS idx_trades_real ON trades(is_replay) WHERE is_replay = FALSE;

-- Create replay_sessions table to track replay sessions
CREATE TABLE IF NOT EXISTS replay_sessions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ,

  -- Replay time range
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

CREATE INDEX IF NOT EXISTS idx_replay_sessions_status ON replay_sessions(status);
CREATE INDEX IF NOT EXISTS idx_replay_sessions_started ON replay_sessions(started_at DESC);

-- Add column comments for documentation
COMMENT ON COLUMN trades.replay_session_id IS 'Links trade to a replay session (NULL for real trades)';
COMMENT ON COLUMN trades.is_replay IS 'True if trade was created during replay mode';
COMMENT ON TABLE replay_sessions IS 'Tracks replay mode sessions for historical data playback';

-- Migration notes:
-- - All existing trades will have replay_session_id = NULL and is_replay = FALSE (real trades)
-- - Replay trades can be filtered out with WHERE is_replay = FALSE or WHERE replay_session_id IS NULL
-- - Replay sessions track progress and can be resumed or analyzed later
