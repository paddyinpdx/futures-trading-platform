-- ============================================================================
-- SIMPLIFY PROFILE STRUCTURE
-- ============================================================================
-- This migration simplifies the trading profile system:
-- 1. Each profile now contains complete configuration (position, entry, exit)
-- 2. Exit settings are direction-specific: long_exit_settings, short_exit_settings
-- 3. is_active column is the source of truth (active_profiles table deprecated)
-- 4. profile_type column is no longer used (kept for backward compat)
-- ============================================================================

-- Add long_exit_settings and short_exit_settings to profiles that have exit_settings
-- This copies existing exit_settings to both directions as a starting point
UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{management,long_exit_settings}',
    settings->'management'->'exit_settings'
)
WHERE settings->'management'->'exit_settings' IS NOT NULL
  AND settings->'management'->'long_exit_settings' IS NULL;

UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{management,short_exit_settings}',
    settings->'management'->'exit_settings'
)
WHERE settings->'management'->'exit_settings' IS NOT NULL
  AND settings->'management'->'short_exit_settings' IS NULL;

-- Ensure DEFAULT profile has is_active = true if no profile is active
UPDATE trading_profiles
SET is_active = true
WHERE name = 'DEFAULT'
  AND NOT EXISTS (SELECT 1 FROM trading_profiles WHERE is_active = true);

-- Add comment explaining the new structure
COMMENT ON TABLE trading_profiles IS 'Trading profiles containing complete configuration: position (what to trade), entry (qualification + restrictions), exit (long/short exit settings). Only one profile can be active at a time (is_active=true).';

COMMENT ON COLUMN trading_profiles.profile_type IS '[DEPRECATED] No longer used. Kept for backward compatibility.';

-- Verify structure
SELECT name, is_active,
       settings->'management'->'long_exit_settings' IS NOT NULL as has_long_exits,
       settings->'management'->'short_exit_settings' IS NOT NULL as has_short_exits
FROM trading_profiles;
