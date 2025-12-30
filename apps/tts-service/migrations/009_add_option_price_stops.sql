-- Migration 009: Add option price stop/target support
-- Allows setting stops and targets at specific option prices (e.g., $6.20)
-- This adds a fourth way to manage trades:
--   1. SPX underlying price (spx_stop_loss, spx_profit_target)
--   2. SPX option % (stop_loss_pct, profit_target_pct)
--   3. SPX option price (stop_loss_option_price, profit_target_option_price) [NEW]

ALTER TABLE trades
ADD COLUMN IF NOT EXISTS stop_loss_option_price NUMERIC(10,2),
ADD COLUMN IF NOT EXISTS profit_target_option_price NUMERIC(10,2);

COMMENT ON COLUMN trades.stop_loss_option_price IS 'Stop loss at specific option price (e.g., $6.20) - alternative to stop_loss_pct or spx_stop_loss';
COMMENT ON COLUMN trades.profit_target_option_price IS 'Profit target at specific option price - alternative to profit_target_pct or spx_profit_target';
