-- Migration: Create backtest_runs table for persistent backtest history
-- Stores run metadata, configuration snapshot, and results

CREATE TABLE backtest_runs (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    name VARCHAR(200),
    profile_name VARCHAR(100) REFERENCES trading_profiles(name) ON DELETE SET NULL,
    config_snapshot JSONB NOT NULL,
    date_range_start DATE NOT NULL,
    date_range_end DATE NOT NULL,
    ticker VARCHAR(20) DEFAULT 'SPX',
    instrument_type VARCHAR(20) DEFAULT 'option',
    quantity INTEGER DEFAULT 1,
    status VARCHAR(20) DEFAULT 'running',
    started_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    error_message TEXT,

    -- Results (populated on completion)
    results JSONB,

    CONSTRAINT check_backtest_status CHECK (status IN ('running', 'completed', 'failed', 'cancelled')),
    CONSTRAINT check_backtest_instrument_type CHECK (instrument_type IN ('option', 'stock', 'future'))
);

-- Index for listing runs by date and status
CREATE INDEX idx_backtest_runs_started_at ON backtest_runs(started_at DESC);
CREATE INDEX idx_backtest_runs_status ON backtest_runs(status);
CREATE INDEX idx_backtest_runs_profile ON backtest_runs(profile_name);

-- Add comments
COMMENT ON TABLE backtest_runs IS 'Historical backtest runs with configuration snapshots and results';
COMMENT ON COLUMN backtest_runs.name IS 'Optional user-friendly name for this run';
COMMENT ON COLUMN backtest_runs.profile_name IS 'Reference to trading profile used (NULL if custom settings)';
COMMENT ON COLUMN backtest_runs.config_snapshot IS 'Full configuration used for this run (preserved even if profile changes)';
COMMENT ON COLUMN backtest_runs.date_range_start IS 'First date of backtest period';
COMMENT ON COLUMN backtest_runs.date_range_end IS 'Last date of backtest period';
COMMENT ON COLUMN backtest_runs.ticker IS 'Ticker symbol (SPX, SPY, MES1, etc.)';
COMMENT ON COLUMN backtest_runs.instrument_type IS 'Type of instrument traded (option, stock, future)';
COMMENT ON COLUMN backtest_runs.quantity IS 'Number of contracts/shares per trade';
COMMENT ON COLUMN backtest_runs.status IS 'Run status: running, completed, failed, cancelled';
COMMENT ON COLUMN backtest_runs.results IS 'JSONB containing metrics, analysis, and statistics';

-- Results JSONB structure documented for reference:
-- {
--   "total_trades": 45,
--   "wins": 28,
--   "losses": 15,
--   "breakevens": 2,
--   "win_rate": 62.22,
--   "total_pnl_dollars": 1250.50,
--   "total_pnl_pct": 8.5,
--   "avg_win_pct": 12.3,
--   "avg_loss_pct": -8.1,
--   "profit_factor": 1.85,
--   "max_drawdown_pct": 15.2,
--   "alerts_processed": 120,
--   "alerts_skipped": 75,
--   "tag_analysis": {...},
--   "time_of_day_analysis": {...},
--   "daily_results": {...}
-- }
