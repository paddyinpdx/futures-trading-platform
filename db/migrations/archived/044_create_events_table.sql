-- Migration: Create events table for durable event logging
-- This table stores all application events (except price_update) for audit/debugging

SET search_path TO public;

CREATE TABLE IF NOT EXISTS events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_type VARCHAR(50) NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Index for querying by event type
CREATE INDEX idx_events_event_type ON events(event_type);

-- Index for time-based queries (most recent first)
CREATE INDEX idx_events_created_at ON events(created_at DESC);

-- Composite index for filtering by type and time
CREATE INDEX idx_events_type_time ON events(event_type, created_at DESC);

COMMENT ON TABLE events IS 'Durable log of application events for audit and debugging';
COMMENT ON COLUMN events.event_type IS 'Event type (e.g., trade_lifecycle, trade_alert_received, error)';
COMMENT ON COLUMN events.payload IS 'Event payload as JSON';
