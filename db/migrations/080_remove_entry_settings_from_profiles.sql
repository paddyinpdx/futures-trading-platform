-- Migration 080: Remove entry_settings from trading profile management settings
-- The retrace entry feature is being removed; all REV/REVM trades now use market entry.
SET search_path TO public;

UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{management}',
    (settings->'management') - 'entry_settings'
)
WHERE settings->'management'->'entry_settings' IS NOT NULL;
