-- Migration: Remove rev_counter_fvgrev gate from trading profile settings
-- The gate has been removed from the codebase. Strip it from existing profiles
-- so stale config doesn't persist in JSONB. The Pydantic model uses extra="ignore"
-- so this is cosmetic, but keeps stored data clean.

SET search_path TO public;

UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{qualification,gates}',
    (settings->'qualification'->'gates') - 'rev_counter_fvgrev'
)
WHERE settings->'qualification'->'gates'->'rev_counter_fvgrev' IS NOT NULL;
