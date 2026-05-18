-- Add exit_reason column to keryx_orders (Phase 3 of IBKR-truth read model).
-- See plans/ibkr-truth-read-model.md for the design.
--
-- Nullable; no backfill. Legacy pre-deploy rows stay NULL forever — only
-- new orders post-deploy carry the column. The Phase 4 historical
-- backfill is a separate gated operation that rewrites keryx_trades.pnl_*,
-- not this column.

SET search_path TO public;

BEGIN;

ALTER TABLE keryx_orders
    ADD COLUMN exit_reason text;

COMMENT ON COLUMN keryx_orders.exit_reason IS 'Why this order was placed, as Keryx intent. Populated at INSERT by the placement site and UPDATEd by stop-management modifies. NULL for order_role=entry. Read by the fill handler when writing trade_exits instead of recomputing reason from exit_settings.targets. See Phase 3 design spec in plans/ibkr-truth-read-model.md.';

COMMIT;
