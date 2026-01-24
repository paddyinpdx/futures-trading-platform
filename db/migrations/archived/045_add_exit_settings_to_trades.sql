-- Migration 045: Add exit_settings jsonb column to trades table
--
-- This consolidates all exit configuration into a single jsonb column on each trade.
-- The exit_settings are resolved and stored at trade entry time, enabling:
-- 1. Clear audit trail of what exit rules were active for each trade
-- 2. Consistent exit checking without re-querying profile settings
-- 3. Support for condition-based exits that reference levels/zones at entry time
--
-- Schema follows ExitSettings model:
-- {
--   "stop_loss": ExitCondition,
--   "take_profit": ExitCondition,
--   "breakeven": BreakevenSettings,
--   "trailing": TrailingSettings,
--   "ema_exit": EMAExitSettings
-- }

SET search_path TO public;

-- Add exit_settings column to trades table
ALTER TABLE trades ADD COLUMN IF NOT EXISTS exit_settings jsonb;

-- Add comment explaining the column
COMMENT ON COLUMN trades.exit_settings IS 'Resolved exit configuration stored at trade entry. Contains stop_loss, take_profit, breakeven, trailing, and ema_exit settings.';

-- Create index for querying trades with specific exit conditions
CREATE INDEX IF NOT EXISTS idx_trades_exit_settings ON trades USING gin (exit_settings);
