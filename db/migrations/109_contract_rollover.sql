-- Migration 109: Contract rollover awareness
-- Adds contract_ticker tracking to prices/trades/fills and contract_rollovers table.

SET search_path TO public;

-- Track which specific contract (e.g., 'MNQM6') each price belongs to.
-- NULL for historical Databento .c.0 data where the contract is unknown.
ALTER TABLE prices ADD COLUMN IF NOT EXISTS contract_ticker TEXT;

-- Track which contract a trade was executed on.
-- NULL for backtest trades (no IBKR connection).
ALTER TABLE trades ADD COLUMN IF NOT EXISTS contract_ticker TEXT;

-- Track which contract a fill was executed on.
ALTER TABLE trade_executions_ibkr ADD COLUMN IF NOT EXISTS contract_ticker TEXT;

-- Record detected contract rollovers for banner display and adjustment logic.
CREATE TABLE IF NOT EXISTS contract_rollovers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticker TEXT NOT NULL,
    old_contract TEXT NOT NULL,
    new_contract TEXT NOT NULL,
    offset_points NUMERIC(10,2),
    detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    tv_converged_at TIMESTAMPTZ,
    dismissed_at TIMESTAMPTZ
);
