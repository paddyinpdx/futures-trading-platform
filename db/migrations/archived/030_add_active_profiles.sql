-- Migration: Create active_profiles table to track active profile per type
-- Replaces the is_active column approach with a dedicated table for 3 active slots

-- Create active_profiles table
CREATE TABLE active_profiles (
    profile_type VARCHAR(10) PRIMARY KEY,
    profile_name VARCHAR(100) NOT NULL REFERENCES trading_profiles(name) ON DELETE CASCADE,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    CONSTRAINT check_active_profile_type CHECK (profile_type IN ('base', 'long', 'short'))
);

-- Add comment explaining the table
COMMENT ON TABLE active_profiles IS
'Tracks which profile is active for each type (base, long, short). System maintains 3 active profiles simultaneously.';

-- Migrate existing active profile to base slot
INSERT INTO active_profiles (profile_type, profile_name)
SELECT 'base', name FROM trading_profiles WHERE is_active = true
LIMIT 1
ON CONFLICT DO NOTHING;

-- Note: We keep the is_active column for backward compatibility during transition
-- It can be removed in a future migration once all code uses active_profiles table
