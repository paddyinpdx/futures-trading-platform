-- Migration 143: Drop legacy denormalized order-id columns from trades
-- See plans/parallel-native-brackets.md (Chunk 9).
--
-- Migration 142 introduced the trade_brackets side-table; the parallel
-- native-bracket controller (commit 61ebf195) routes all order-id reads
-- and writes through it. The trade-level entry_order_id / stop_order_id /
-- tp_order_ids columns were kept around for a release as a fallback path
-- in find_by_order_id and the reconciler's _collect_known_order_ids.
--
-- Pre-deploy gate (carryover from Chunk 3): zero open trades at
-- migration time. There is no in-flight data to backfill — the new
-- design has been the only writer since Chunk 3.

SET search_path TO public;

ALTER TABLE trades
    DROP COLUMN IF EXISTS entry_order_id,
    DROP COLUMN IF EXISTS stop_order_id,
    DROP COLUMN IF EXISTS tp_order_ids;
