-- Migration 069: Replace zone_proximity/fvg/fvgrev with unified zone_health
--
-- The qualification pipeline now uses a single "Zone Health" scoring stage
-- instead of three separate stages (zone_proximity, fvg, fvgrev).
--
-- This migrates the JSONB settings in trading_profiles.

UPDATE trading_profiles
SET settings = jsonb_set(
    settings #- '{qualification,zone_proximity}'
             #- '{qualification,fvg}'
             #- '{qualification,fvgrev}',
    '{qualification,zone_health}',
    '{"aligned_bonus": 40, "opposing_penalty": -50, "max_distance": 50.0}'
)
WHERE settings->'qualification' IS NOT NULL;
