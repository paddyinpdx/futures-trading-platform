-- ============================================================================
-- ADD POSITION CONFIG TO TRADING PROFILES
-- ============================================================================
-- Adds the new 'position' section to trading profile settings.
-- Position config defines WHAT to trade (ticker, quantity, instrument type).
--
-- This migration:
-- 1. Adds position config to DEFAULT profile (10 MES futures)
-- 2. Adds position config to any profiles missing it (with SPX defaults)
-- ============================================================================

-- 1. Update DEFAULT profile with position config (10 MES futures)
UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{position}',
    '{
        "ticker": "MES1",
        "instrument_type": "future",
        "quantity": 10,
        "strike_selection": "ATM"
    }'::jsonb,
    true  -- create if not exists
),
updated_at = NOW()
WHERE name = 'DEFAULT';

-- 2. Add default position config to any other profiles that don't have it
-- (Uses SPX options with quantity 1 as default)
UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{position}',
    '{
        "ticker": "SPX",
        "instrument_type": "option",
        "quantity": 1,
        "strike_selection": "ATM"
    }'::jsonb,
    true  -- create if not exists
),
updated_at = NOW()
WHERE name != 'DEFAULT'
  AND NOT (settings ? 'position');

-- 3. Verify the update
SELECT name,
       settings->'position' as position_config
FROM trading_profiles
WHERE settings ? 'position';
