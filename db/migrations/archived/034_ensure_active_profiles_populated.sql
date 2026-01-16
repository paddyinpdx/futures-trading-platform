-- ============================================================================
-- ENSURE ACTIVE_PROFILES TABLE IS POPULATED
-- ============================================================================
-- The active_profiles table is now the source of truth for which profiles are
-- active. This migration ensures all 3 slots (base, long, short) are populated.
--
-- The is_active column on trading_profiles is kept for API compatibility
-- but should be treated as derived from the base slot in active_profiles.
--
-- NOTE: This migration only populates active_profiles if the DEFAULT profile
-- exists. In test environments where DEFAULT may not exist, these inserts
-- will be skipped (no error).
-- ============================================================================

-- 1. Ensure DEFAULT profile is in base slot if no base profile active
-- Only insert if DEFAULT profile exists in trading_profiles
INSERT INTO active_profiles (profile_type, profile_name)
SELECT 'base', 'DEFAULT'
WHERE EXISTS (SELECT 1 FROM trading_profiles WHERE name = 'DEFAULT')
  AND NOT EXISTS (SELECT 1 FROM active_profiles WHERE profile_type = 'base')
ON CONFLICT (profile_type) DO NOTHING;

-- 2. Ensure DEFAULT profile is in long slot if no long profile active
INSERT INTO active_profiles (profile_type, profile_name)
SELECT 'long', 'DEFAULT'
WHERE EXISTS (SELECT 1 FROM trading_profiles WHERE name = 'DEFAULT')
  AND NOT EXISTS (SELECT 1 FROM active_profiles WHERE profile_type = 'long')
ON CONFLICT (profile_type) DO NOTHING;

-- 3. Ensure DEFAULT profile is in short slot if no short profile active
INSERT INTO active_profiles (profile_type, profile_name)
SELECT 'short', 'DEFAULT'
WHERE EXISTS (SELECT 1 FROM trading_profiles WHERE name = 'DEFAULT')
  AND NOT EXISTS (SELECT 1 FROM active_profiles WHERE profile_type = 'short')
ON CONFLICT (profile_type) DO NOTHING;

-- 4. Sync is_active column with base slot (for backward compatibility)
-- First reset all
UPDATE trading_profiles SET is_active = false;

-- Then set is_active for profile in base slot
UPDATE trading_profiles tp
SET is_active = true
FROM active_profiles ap
WHERE ap.profile_type = 'base'
  AND LOWER(tp.name) = LOWER(ap.profile_name);

-- 5. Verify
SELECT profile_type, profile_name FROM active_profiles ORDER BY profile_type;
SELECT name, is_active FROM trading_profiles WHERE is_active = true;
