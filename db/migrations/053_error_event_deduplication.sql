-- Migration: Error event deduplication
-- Adds columns to deduplicate repeated error events by storing a count instead of multiple rows
SET search_path TO public;

-- Add deduplication columns
ALTER TABLE events ADD COLUMN IF NOT EXISTS error_hash TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS occurrence_count INTEGER DEFAULT 1;
ALTER TABLE events ADD COLUMN IF NOT EXISTS first_seen_at TIMESTAMPTZ;

-- Create unique index for upsert conflict detection (only for error events with hash)
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_error_hash
ON events (error_hash)
WHERE error_hash IS NOT NULL;

-- For existing error events, set first_seen_at = created_at
UPDATE events
SET first_seen_at = created_at
WHERE event_type = 'ErrorRaisedEvent' AND first_seen_at IS NULL;
