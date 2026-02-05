-- Migration 068: Remove threshold fields from profile JSONB
-- These mathematical breakpoints are now hardcoded constants in _qualification.py.
-- They were never trading preferences — they define statistical boundaries
-- (e.g., "opinion >= 8.0 is prime") that don't vary between profiles.
--
-- Removed fields (7 total):
--   conditions.opinion_boost.prime_threshold (8.0)
--   conditions.opinion_boost.developing_threshold (6.0)
--   conditions.opinion_boost.weak_threshold (4.0)
--   conditions.overextension_boost.extreme_threshold (2.0)
--   conditions.overextension_boost.high_threshold (1.5)
--   zone_proximity.max_distance (300.0)
--   fvgrev.zone_depth_threshold_pct (50)

-- Strip opinion_boost thresholds
UPDATE trading_profiles
SET settings = jsonb_set(
  settings,
  '{qualification,conditions,opinion_boost}',
  (settings->'qualification'->'conditions'->'opinion_boost')
    - 'prime_threshold'
    - 'developing_threshold'
    - 'weak_threshold'
)
WHERE settings->'qualification'->'conditions'->'opinion_boost' ?| ARRAY['prime_threshold', 'developing_threshold', 'weak_threshold'];

-- Strip overextension_boost thresholds
UPDATE trading_profiles
SET settings = jsonb_set(
  settings,
  '{qualification,conditions,overextension_boost}',
  (settings->'qualification'->'conditions'->'overextension_boost')
    - 'extreme_threshold'
    - 'high_threshold'
)
WHERE settings->'qualification'->'conditions'->'overextension_boost' ?| ARRAY['extreme_threshold', 'high_threshold'];

-- Strip zone_proximity.max_distance
UPDATE trading_profiles
SET settings = jsonb_set(
  settings,
  '{qualification,zone_proximity}',
  (settings->'qualification'->'zone_proximity') - 'max_distance'
)
WHERE settings->'qualification'->'zone_proximity' ? 'max_distance';

-- Strip fvgrev.zone_depth_threshold_pct
UPDATE trading_profiles
SET settings = jsonb_set(
  settings,
  '{qualification,fvgrev}',
  (settings->'qualification'->'fvgrev') - 'zone_depth_threshold_pct'
)
WHERE settings->'qualification'->'fvgrev' ? 'zone_depth_threshold_pct';
