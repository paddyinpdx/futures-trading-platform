-- Migration: Create system_settings table
-- Purpose: Store runtime settings in database instead of YAML file
-- This fixes the bug where settings (like require_approval) don't persist across restarts

SET search_path TO public;

-- Key-value storage for system settings
-- Using JSONB for value allows any type (bool, int, string, null)
CREATE TABLE IF NOT EXISTS system_settings (
    key VARCHAR(100) PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Create index for quick lookups (though with few rows, this is mainly for consistency)
CREATE INDEX IF NOT EXISTS idx_system_settings_updated_at ON system_settings(updated_at);

-- Insert default values for all runtime settings
-- These match the current defaults in SystemConfig
INSERT INTO system_settings (key, value) VALUES
    ('enabled', 'true'),
    ('live_trading', 'false'),
    ('announce_trades', 'true'),
    ('announce_report', 'true'),
    ('require_approval_always', 'false'),
    ('mock_rth_start_time', 'null')
ON CONFLICT (key) DO NOTHING;

-- Add comment explaining the table
COMMENT ON TABLE system_settings IS 'Runtime system settings that persist across restarts. Settings that need hot-reload capability.';
COMMENT ON COLUMN system_settings.key IS 'Setting identifier (e.g., live_trading, require_approval_always)';
COMMENT ON COLUMN system_settings.value IS 'Setting value as JSONB (supports bool, int, string, null)';
