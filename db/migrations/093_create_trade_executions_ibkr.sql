-- Migration 093: Create trade_executions_ibkr table
-- Stores IBKR execution/fill details with FK to trades

SET search_path TO public;

CREATE TABLE trade_executions_ibkr (
    id              uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    trade_id        uuid REFERENCES trades(id) ON DELETE CASCADE,  -- nullable for orphan executions
    exec_id         text NOT NULL UNIQUE,       -- IBKR execution ID (dedup key)
    order_id        integer NOT NULL,           -- IBKR orderId
    perm_id         integer NOT NULL,
    acct_number     text NOT NULL,
    ticker          text NOT NULL,              -- Keryx ticker (MES, MNQ)
    side            text NOT NULL,              -- BUY / SELL
    quantity        numeric(10,2) NOT NULL,     -- contracts filled
    price           numeric(10,4) NOT NULL,     -- fill price
    avg_price       numeric(10,4) NOT NULL,
    cum_qty         numeric(10,2) NOT NULL,
    exchange        text NOT NULL,
    order_ref       text,
    commission      numeric(10,4),              -- arrives async, nullable initially
    commission_currency text,
    realized_pnl    numeric(10,4),              -- arrives async, nullable initially
    executed_at     timestamptz NOT NULL,
    created_at      timestamptz DEFAULT now()
);

CREATE INDEX idx_trade_exec_ibkr_trade_id    ON trade_executions_ibkr(trade_id);
CREATE INDEX idx_trade_exec_ibkr_order_id    ON trade_executions_ibkr(order_id);
CREATE INDEX idx_trade_exec_ibkr_executed_at ON trade_executions_ibkr(executed_at);
