-- Add exit_order_id to trade_exits for fill reconciliation
-- Allows matching IBKR fills to the correct exit row when multiple
-- exit orders exist (e.g., scale-out + remainder close).

SET search_path TO public;

ALTER TABLE trade_exits ADD COLUMN exit_order_id TEXT;

-- Index for fast lookups during reconciliation
CREATE INDEX idx_trade_exits_exit_order_id ON trade_exits (exit_order_id) WHERE exit_order_id IS NOT NULL;
