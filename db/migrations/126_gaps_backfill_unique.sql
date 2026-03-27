-- Migration 126: Add unique constraint on gaps for backfill deduplication
-- Enables ON CONFLICT DO NOTHING during CSV backfill gap insertion

SET search_path TO public;

CREATE UNIQUE INDEX idx_gaps_backfill_unique ON gaps
    USING btree (ticker, created_at);
