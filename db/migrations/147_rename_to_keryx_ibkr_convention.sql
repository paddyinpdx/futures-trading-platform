-- Rename IBKR-related tables (and one FK column) to the keryx_*/ibkr_*
-- convention.
--
-- Scope:
--   1. Rename five tables: trades, trade_brackets, trade_orders_keryx,
--      trade_orders_ibkr, trade_executions_ibkr.
--   2. Rename ibkr_errors.trade_orders_keryx_id → keryx_orders_id (the
--      FK column embedded the old table name and is referenced by code
--      that now expects the new name).
--   3. Rename the matching index idx_ibkr_errors_trade_orders_keryx_id.
--
-- Names lie about ownership in the current schema: trade_orders_keryx and
-- trade_orders_ibkr LOOK symmetric, but have different writer invariants
-- (Keryx-action paths vs ib_async event handlers). trades and trade_brackets
-- lack the keryx_ prefix even though they share the unidirectional-intent
-- rule. Renaming makes the writer-side readable from a column list.
--
-- Per plans/rename-refactor.md PR3. Denorm-column drop on keryx_brackets
-- (ibkr_entry_order_id, ibkr_stop_order_id, ibkr_tp_order_id) is queued
-- as a follow-up (PR3b) — it touches the BracketRow output shape and is
-- worth a focused review.
--
-- PostgreSQL keeps constraint/index/sequence names stable across RENAME,
-- so existing FK and PK constraint names still embed the old table names
-- (e.g., trade_brackets_pkey on keryx_brackets, trades_status_check on
-- keryx_trades). Operationally surprising on \d output but semantically
-- correct; left untouched here to keep this migration's scope crisp.

SET search_path TO public;

ALTER TABLE trades                  RENAME TO keryx_trades;
ALTER TABLE trade_brackets          RENAME TO keryx_brackets;
ALTER TABLE trade_orders_keryx      RENAME TO keryx_orders;
ALTER TABLE trade_orders_ibkr       RENAME TO ibkr_orders;
ALTER TABLE trade_executions_ibkr   RENAME TO ibkr_executions;

-- The ibkr_errors FK column embeds the old table name. Rename it to follow
-- the keryx_* convention so code references match the column.
ALTER TABLE ibkr_errors RENAME COLUMN trade_orders_keryx_id TO keryx_orders_id;
ALTER INDEX idx_ibkr_errors_trade_orders_keryx_id RENAME TO idx_ibkr_errors_keryx_orders_id;
