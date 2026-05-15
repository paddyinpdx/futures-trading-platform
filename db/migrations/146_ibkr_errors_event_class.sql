-- 146_ibkr_errors_event_class.sql
--
-- Phase 1 of the IBKR-event observability refactor (plans/ibkr-event-observability.md).
-- Extends ibkr_errors so a single chokepoint can record every IBKR-derived event
-- (rejections, warnings, lifecycle, stuck-pending, position-mismatch, ...) with
-- a uniform classification and restart-safe dedupe key.
--
-- All three columns are nullable. Existing rows have no event_class — back-fill
-- is intentionally deferred (the planning doc tracks it as Phase 3 work, gated on
-- whether downstream consumers actually need it). dedupe_key + pushed_at are
-- per-class natural keys that didn't exist before this refactor.

SET search_path TO public;

ALTER TABLE ibkr_errors
    ADD COLUMN event_class text,
    ADD COLUMN pushed_at   timestamp with time zone,
    ADD COLUMN dedupe_key  text;

-- Recent-window lookup for restart-safe dedupe:
--   SELECT 1 FROM ibkr_errors WHERE dedupe_key = $1 AND pushed_at > NOW() - $2::interval
CREATE INDEX ibkr_errors_dedupe_key_pushed_at_idx
    ON ibkr_errors (dedupe_key, pushed_at DESC)
    WHERE dedupe_key IS NOT NULL;

COMMENT ON COLUMN ibkr_errors.event_class IS
    'Discriminator from services/ibkr_events.IbkrEventClass — order_rejection, order_lifecycle, order_warning, connectivity, etc. Null on rows written before migration 146.';

COMMENT ON COLUMN ibkr_errors.pushed_at IS
    'When a Pushover notification was sent for this event. Null = no push (policy said suppress, or pre-146 row).';

COMMENT ON COLUMN ibkr_errors.dedupe_key IS
    'Per-class natural key for restart-safe dedupe. Example: ''stuck_leg:{leg_id}'', ''position_mismatch:{signature}''. Null on rows that do not participate in dedupe.';
