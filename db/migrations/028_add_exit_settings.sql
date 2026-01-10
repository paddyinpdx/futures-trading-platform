-- Migration: Add exit_settings JSONB column to trades table
-- Supports condition-based exits (replaces percentage-based exits)

-- Add exit_settings column for condition-based exit configuration
ALTER TABLE trades
ADD COLUMN exit_settings jsonb;

COMMENT ON COLUMN trades.exit_settings IS
'Condition-based exit configuration: {take_profit: ExitCondition, stop_loss: ExitCondition, breakeven_trigger: ExitCondition}. Replaces legacy percentage-based exits.';

-- Add index for querying trades by exit condition type
CREATE INDEX idx_trades_exit_settings ON trades USING gin (exit_settings);
