-- Migration: Link trades to backtest runs
-- Adds backtest_run_id column to trades table for tracking which run generated them

-- 1. Add column to trades table
ALTER TABLE trades ADD COLUMN backtest_run_id UUID
    REFERENCES backtest_runs(id) ON DELETE CASCADE;

-- 2. Index for finding trades by backtest run (partial - only backtest trades)
CREATE INDEX idx_trades_backtest_run ON trades(backtest_run_id)
    WHERE backtest_run_id IS NOT NULL;

-- 3. Add comment
COMMENT ON COLUMN trades.backtest_run_id IS 'Reference to backtest run that generated this trade (NULL for live trades)';
