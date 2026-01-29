-- Migration 058: Create trade_exits table for scale-out partial exit tracking
-- Tracks each partial exit in a scale-out strategy

CREATE TABLE trade_exits (
    id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    trade_id uuid NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    exit_sequence integer NOT NULL,      -- 1, 2, 3... for ordering
    quantity integer NOT NULL,
    exit_price numeric(10,2) NOT NULL,
    exit_reason varchar(50) NOT NULL,    -- target_1, target_2, stop_loss, runner_be_exit
    pnl_points numeric(10,2) NOT NULL,
    pnl_dollars numeric(10,2) NOT NULL,
    closed_at timestamptz NOT NULL,
    created_at timestamptz DEFAULT now()
);

-- Index for quick lookups by trade_id
CREATE INDEX idx_trade_exits_trade_id ON trade_exits(trade_id);

-- Comments for documentation
COMMENT ON TABLE trade_exits IS 'Tracks individual partial exits for scale-out trading strategies';
COMMENT ON COLUMN trade_exits.exit_sequence IS 'Order of this exit (1 = first target, 2 = second, etc.)';
COMMENT ON COLUMN trade_exits.exit_reason IS 'Why this exit triggered: target_1, target_2, stop_loss, runner_be_exit, etc.';
COMMENT ON COLUMN trade_exits.pnl_points IS 'P&L in points for this partial exit';
COMMENT ON COLUMN trade_exits.pnl_dollars IS 'P&L in dollars for this partial exit (quantity * multiplier * points)';
COMMENT ON COLUMN trade_exits.closed_at IS 'When this partial exit occurred';
