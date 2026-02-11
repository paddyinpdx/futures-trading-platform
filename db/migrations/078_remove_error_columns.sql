-- Remove error-tracking columns from events table
-- The ErrorService feature has been removed; errors are now handled via log_error()
SET search_path TO public;

-- Drop indexes first
DROP INDEX IF EXISTS idx_events_error_hash;
DROP INDEX IF EXISTS idx_events_dismissed_at;

-- Drop error-tracking columns
ALTER TABLE events
    DROP COLUMN IF EXISTS error_hash,
    DROP COLUMN IF EXISTS occurrence_count,
    DROP COLUMN IF EXISTS first_seen_at,
    DROP COLUMN IF EXISTS dismissed_at;
