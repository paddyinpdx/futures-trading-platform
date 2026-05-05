-- Migration 140: Create trade_orders_ibkr table
-- Captures every IBKR order's full lifecycle (placement, status transitions,
-- modifications, cancellation, fill) so operators can diagnose without leaving
-- Keryx. trade_executions_ibkr only captures fills; this captures everything.

SET search_path TO public;

CREATE TABLE trade_orders_ibkr (
    id                  uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    perm_id             bigint NOT NULL UNIQUE,        -- IBKR permanent ID, dedup key
    order_id            integer NOT NULL,              -- session-scoped IBKR orderId
    trade_id            uuid REFERENCES trades(id) ON DELETE CASCADE,  -- nullable until linked
    ticker              text NOT NULL,                 -- Keryx ticker (MES, MNQ)
    contract_ticker     text,                          -- IBKR contract symbol (MNQM6)
    action              text NOT NULL,                 -- BUY / SELL
    order_type          text NOT NULL,                 -- MKT / LMT / STP / STP_LMT
    quantity            numeric(10,2) NOT NULL,
    limit_price         numeric(10,4),
    aux_price           numeric(10,4),                 -- stop trigger price
    tif                 text,                          -- DAY / GTC / GTD
    oca_group           text,
    oca_type            integer,
    parent_order_id     integer,
    transmit            boolean,
    outside_rth         boolean,
    status              text NOT NULL,                 -- latest IBKR status
    filled_qty          numeric(10,2) NOT NULL DEFAULT 0,
    remaining_qty       numeric(10,2) NOT NULL DEFAULT 0,
    avg_fill_price      numeric(10,4),
    submitted_at        timestamptz NOT NULL,          -- first sighting
    last_status_at      timestamptz NOT NULL,          -- most recent status change
    created_at          timestamptz DEFAULT now() NOT NULL,
    updated_at          timestamptz DEFAULT now() NOT NULL
);

CREATE INDEX idx_trade_orders_ibkr_order_id     ON trade_orders_ibkr(order_id);
CREATE INDEX idx_trade_orders_ibkr_trade_id     ON trade_orders_ibkr(trade_id);
CREATE INDEX idx_trade_orders_ibkr_submitted_at ON trade_orders_ibkr(submitted_at);
