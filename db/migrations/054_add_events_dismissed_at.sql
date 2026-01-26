-- Migration: Add dismissed_at column to events table for soft delete
-- This allows users to dismiss errors from the UI without permanently deleting them

SET search_path TO public;

-- Add dismissed_at column (NULL = not dismissed, timestamp = when dismissed)
ALTER TABLE events ADD COLUMN IF NOT EXISTS dismissed_at TIMESTAMP WITH TIME ZONE;

-- Index for efficient filtering of non-dismissed errors
CREATE INDEX IF NOT EXISTS idx_events_dismissed_at ON events (dismissed_at) WHERE dismissed_at IS NULL;
