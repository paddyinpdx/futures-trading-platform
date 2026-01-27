-- Rename min_confidence to min_qualified_trade_alert_score in trading profiles
-- This is a JSONB field update, not a column rename

SET search_path TO public;

-- Update all trading profiles to use new field name
UPDATE trading_profiles
SET settings = jsonb_set(
    settings #- '{qualification,min_confidence}',
    '{qualification,min_qualified_trade_alert_score}',
    settings->'qualification'->'min_confidence'
)
WHERE settings->'qualification'->'min_confidence' IS NOT NULL;
