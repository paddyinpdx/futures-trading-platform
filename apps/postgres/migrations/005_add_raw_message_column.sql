-- Migration: Add raw_message column to track original inbound message payload

-- Add raw_message to alerts table
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS raw_message TEXT;

-- Add raw_message to levels table
ALTER TABLE levels ADD COLUMN IF NOT EXISTS raw_message TEXT;

-- Add raw_message to zones table
ALTER TABLE zones ADD COLUMN IF NOT EXISTS raw_message TEXT;

-- Add raw_message to gaps table
ALTER TABLE gaps ADD COLUMN IF NOT EXISTS raw_message TEXT;

-- Add indexes for searching by raw message content
CREATE INDEX IF NOT EXISTS idx_alerts_raw_message ON alerts USING gin(to_tsvector('english', raw_message));
CREATE INDEX IF NOT EXISTS idx_levels_raw_message ON levels USING gin(to_tsvector('english', raw_message));
