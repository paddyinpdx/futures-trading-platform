-- Migration 127: Soft-replace backfill
--
-- Instead of deleting alerts/levels/zones/gaps during CSV backfill,
-- mark them as replaced by linking to the backfill_history record.
-- Old rows persist so trade FK chains remain intact.

SET search_path TO public;

-- Add replaced_by_backfill_id to all TV-sourced tables
ALTER TABLE trade_alerts ADD COLUMN replaced_by_backfill_id INTEGER REFERENCES backfill_history(id);
ALTER TABLE levels ADD COLUMN replaced_by_backfill_id INTEGER REFERENCES backfill_history(id);
ALTER TABLE zones ADD COLUMN replaced_by_backfill_id INTEGER REFERENCES backfill_history(id);
ALTER TABLE gaps ADD COLUMN replaced_by_backfill_id INTEGER REFERENCES backfill_history(id);

-- Replace unique indexes with partial indexes (only enforce uniqueness on active rows)
DROP INDEX IF EXISTS idx_trade_alerts_backfill_unique;
CREATE UNIQUE INDEX idx_trade_alerts_backfill_unique ON trade_alerts
    USING btree (ticker, source, direction, created_at)
    WHERE replaced_by_backfill_id IS NULL;

DROP INDEX IF EXISTS idx_levels_backfill_unique;
CREATE UNIQUE INDEX idx_levels_backfill_unique ON levels
    USING btree (ticker, source, name, created_at)
    WHERE replaced_by_backfill_id IS NULL;

DROP INDEX IF EXISTS idx_zones_backfill_unique;
CREATE UNIQUE INDEX idx_zones_backfill_unique ON zones
    USING btree (ticker, name, created_at)
    WHERE replaced_by_backfill_id IS NULL;

-- Replace gap unique index (from migration 126) with partial version
DROP INDEX IF EXISTS idx_gaps_backfill_unique;
CREATE UNIQUE INDEX idx_gaps_backfill_unique ON gaps
    USING btree (ticker, created_at)
    WHERE replaced_by_backfill_id IS NULL;

-- Performance indexes for filtering replaced rows
CREATE INDEX idx_trade_alerts_replaced ON trade_alerts (replaced_by_backfill_id) WHERE replaced_by_backfill_id IS NOT NULL;
CREATE INDEX idx_levels_replaced ON levels (replaced_by_backfill_id) WHERE replaced_by_backfill_id IS NOT NULL;
CREATE INDEX idx_zones_replaced ON zones (replaced_by_backfill_id) WHERE replaced_by_backfill_id IS NOT NULL;
CREATE INDEX idx_gaps_replaced ON gaps (replaced_by_backfill_id) WHERE replaced_by_backfill_id IS NOT NULL;
