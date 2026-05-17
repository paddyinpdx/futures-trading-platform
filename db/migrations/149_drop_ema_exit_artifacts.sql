-- ============================================================================
-- Drop residual ema_exit artifacts
-- ============================================================================
-- Removes the now-defunct EMA exit feature from stored data:
-- 1. Strip "ema_exit" subkey from trading_profiles.settings.management.exit_settings
-- 2. Strip "ema_exit" subkey from keryx_trades.exit_settings (resolved per-trade copy)
-- 3. Fix outdated COMMENT on keryx_trades.exit_settings column
--
-- The EMA exit feature was removed in Phase 13 of the local-reversal-detection
-- plan (2026-03-14). The ExitSettings Pydantic model has since silently dropped
-- ema_exit at load time; this migration cleans the underlying JSONB so the load
-- shim can be retired and stored data matches the supported shape.
-- ============================================================================

SET search_path TO public;

BEGIN;

UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{management,exit_settings}',
    (settings #> '{management,exit_settings}') - 'ema_exit',
    false
)
WHERE settings #> '{management,exit_settings,ema_exit}' IS NOT NULL;

UPDATE keryx_trades
SET exit_settings = exit_settings - 'ema_exit'
WHERE exit_settings ? 'ema_exit';

COMMENT ON COLUMN keryx_trades.exit_settings IS 'Resolved exit configuration stored at trade entry. Contains stop_loss and take_profit settings.';

COMMIT;
