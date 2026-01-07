-- Migration: Create trading_profiles table for database-backed configuration
-- Replaces user-configurable sections of trading.yml with named profiles

-- 1. Create function for auto-updating updated_at (if not exists)
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 2. Create trading_profiles table
CREATE TABLE trading_profiles (
    name VARCHAR(100) PRIMARY KEY,
    settings JSONB NOT NULL,
    is_active BOOLEAN DEFAULT false,
    is_system BOOLEAN DEFAULT false,
    description TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- 3. Only one active profile at a time (partial unique index)
CREATE UNIQUE INDEX idx_trading_profiles_active
    ON trading_profiles(is_active) WHERE is_active = true;

-- 4. Auto-update updated_at on changes
CREATE TRIGGER update_trading_profiles_updated_at
    BEFORE UPDATE ON trading_profiles
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- 5. Add comments
COMMENT ON TABLE trading_profiles IS 'Named trading configurations containing qualification and management settings';
COMMENT ON COLUMN trading_profiles.name IS 'Profile name (primary key), e.g., DEFAULT, Aggressive, Conservative';
COMMENT ON COLUMN trading_profiles.settings IS 'JSONB containing qualification and management settings';
COMMENT ON COLUMN trading_profiles.is_active IS 'Whether this profile is currently active for live trading (only one can be true)';
COMMENT ON COLUMN trading_profiles.is_system IS 'System profiles (like DEFAULT) cannot be modified or deleted';
COMMENT ON COLUMN trading_profiles.description IS 'Optional description of this profile';
