-- Migration 010: Make stop_loss_pct and profit_target_pct nullable
-- These columns are mutually exclusive with option price stops and SPX price stops
-- so they need to be nullable when using alternative stop methods

ALTER TABLE trades
ALTER COLUMN stop_loss_pct DROP NOT NULL,
ALTER COLUMN profit_target_pct DROP NOT NULL;

COMMENT ON COLUMN trades.stop_loss_pct IS 'Stop loss percentage (nullable - use when not using option price or SPX price stops)';
COMMENT ON COLUMN trades.profit_target_pct IS 'Profit target percentage (nullable - use when not using option price or SPX price targets)';
