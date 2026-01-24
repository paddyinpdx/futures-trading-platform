-- Migration: Create trade_logs table for trade lifecycle logging
-- Date: 2026-01-22

SET search_path TO public;

CREATE TABLE trade_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    trade_id UUID NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    log TEXT NOT NULL,
    context_time_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Index for efficient lookup by trade_id
CREATE INDEX idx_trade_logs_trade_id ON trade_logs(trade_id);

-- Index for time-ordered queries
CREATE INDEX idx_trade_logs_context_time ON trade_logs(trade_id, context_time_at);

COMMENT ON TABLE trade_logs IS 'Logs for trade lifecycle events (open, exit checks, close)';
COMMENT ON COLUMN trade_logs.context_time_at IS 'The logical time of the event (may be historical for backtests)';
