-- Migration 067: Remove dead qualification fields from profile JSONB
-- These fields were removed from the Pydantic schema but still exist in stored profiles.
-- QualificationSettings uses extra="forbid", so stale keys cause ValidationError.
--
-- Removed fields:
--   time_rules (removed in P5, commit ef463ac)
--   bias_levels (removed in P5, commit ef463ac)
--   bias_threshold (removed in P5, commit ef463ac)
--   custom_rules (removed 2026-02-05, never used by any profile)

UPDATE trading_profiles
SET settings = settings
  || jsonb_build_object(
       'qualification',
       (settings->'qualification')
         - 'time_rules'
         - 'bias_levels'
         - 'bias_threshold'
         - 'custom_rules'
     )
WHERE settings->'qualification' ?| ARRAY['time_rules', 'bias_levels', 'bias_threshold', 'custom_rules'];
