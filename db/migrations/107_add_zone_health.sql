-- Migration 107: Add health column to zones table
-- Part of Unified Zone Lifecycle (health-based invalidation)

SET search_path TO public;

ALTER TABLE zones ADD COLUMN health numeric(5,4) NOT NULL DEFAULT 1.0;
COMMENT ON COLUMN zones.health IS 'Zone health ratio 0.0-1.0. Updated on each 5m bar close. 0 = fully depleted.';
