-- ============================================================================
-- Add config_snapshot column to trades table
-- ============================================================================
-- Stores the full trading configuration that was in effect when the trade
-- was opened, enabling:
-- - Understanding why specific decisions were made
-- - Comparing different strategies over time
-- - Reproducing backtest results
-- - Auditing trade behavior

ALTER TABLE trades ADD COLUMN IF NOT EXISTS config_snapshot JSONB;

-- Add index for querying by specific config values
CREATE INDEX IF NOT EXISTS idx_trades_config_snapshot ON trades USING GIN (config_snapshot);

-- Backfill existing trades with NULL (config unknown)
-- Future trades will have config captured at open time

COMMENT ON COLUMN trades.config_snapshot IS 'Snapshot of trading and signal qualification config at trade open time';

-- Example config_snapshot structure:
-- {
--   "profit_target_pct": 50,
--   "stop_loss_pct": 30,
--   "max_open_trades": 10,
--   "breakeven": { "trigger_pct": 35, "move_stop_pct": 10 },
--   "eod_risk_close": { "enabled": true, "time": "12:45", "threshold_pct": -20 },
--   "enrichment": {
--     "enabled": true,
--     "min_confidence": 75,
--     "bias_threshold": 0.6,
--     "bias_adjustment": { "aligned": 10, "opposed": -15 },
--     "proximity": { ... },
--     "confluence": { ... }
--   }
-- }
