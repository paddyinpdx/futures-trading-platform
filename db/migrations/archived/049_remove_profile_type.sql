-- Migration: Remove deprecated profile_type column and active_profiles table
-- Part of profile type safety cleanup (profile-type-safety.md plan)
--
-- profile_type was added for a long/short/base profile system that was never used.
-- All profiles now use the same structure with exit_settings containing all exit conditions.

SET search_path TO public;

-- Drop the active_profiles table (no longer used)
DROP TABLE IF EXISTS active_profiles CASCADE;

-- Drop the index on profile_type
DROP INDEX IF EXISTS idx_trading_profiles_type;

-- Drop the constraint and column from trading_profiles
ALTER TABLE trading_profiles DROP CONSTRAINT IF EXISTS check_profile_type;
ALTER TABLE trading_profiles DROP COLUMN IF EXISTS profile_type;

-- Verify the change
SELECT column_name, data_type
FROM information_schema.columns
WHERE table_name = 'trading_profiles'
ORDER BY ordinal_position;
