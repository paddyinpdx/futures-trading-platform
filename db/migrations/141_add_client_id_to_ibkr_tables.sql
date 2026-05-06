-- Migration 141: Capture IBKR clientId on order/execution rows
-- IBKR tags every order with the API client that placed it (Keryx connects
-- with client_id=1; manual TWS / IBKR Mobile orders come through with
-- different IDs, typically 0). Capturing this lets the reconciler scope
-- orphan/ghost/stale checks to Keryx-issued rows only, and lets the
-- Orders modal label rows as "Keryx" vs "Manual".
--
-- Backfill heuristic: rows where trade_id is populated were Keryx-placed
-- (trade_id only gets set when _resolve_trade_id matches order_id against
-- one of a trade's tracked IDs — entry/stop/tp/exit). Rows with NULL
-- trade_id are either manual orders or sync-pulled orders that never
-- matched — both cases where treating as non-Keryx is correct.
--
-- Going forward, _store_order_event and _store_execution will populate
-- client_id from the live IBKR event, so attribution stops depending on
-- the trade_id heuristic.

SET search_path TO public;

ALTER TABLE trade_orders_ibkr
    ADD COLUMN client_id integer;

ALTER TABLE trade_executions_ibkr
    ADD COLUMN client_id integer;

UPDATE trade_orders_ibkr
    SET client_id = 1
    WHERE trade_id IS NOT NULL;

UPDATE trade_executions_ibkr
    SET client_id = 1
    WHERE trade_id IS NOT NULL;

CREATE INDEX idx_trade_orders_ibkr_client_id     ON trade_orders_ibkr(client_id);
CREATE INDEX idx_trade_executions_ibkr_client_id ON trade_executions_ibkr(client_id);
