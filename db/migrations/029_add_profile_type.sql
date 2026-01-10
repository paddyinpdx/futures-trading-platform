-- Migration: Add profile_type column to trading_profiles
-- This enables separate profiles for base settings, long trades, and short trades

-- Add profile_type column with default 'base'
ALTER TABLE trading_profiles
ADD COLUMN profile_type VARCHAR(10) DEFAULT 'base' NOT NULL;

-- Add constraint to ensure valid profile types
ALTER TABLE trading_profiles
ADD CONSTRAINT check_profile_type
CHECK (profile_type IN ('base', 'long', 'short'));

-- Add comment explaining the column
COMMENT ON COLUMN trading_profiles.profile_type IS
'Profile type: base (qualification + management), long (exit_settings for bullish), short (exit_settings for bearish)';

-- Create index for efficient lookups by profile_type
CREATE INDEX idx_trading_profiles_type ON trading_profiles(profile_type);
