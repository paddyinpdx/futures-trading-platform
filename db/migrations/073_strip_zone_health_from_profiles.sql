-- ============================================================================
-- Migration 073: Strip remaining scoring config keys from profile JSONB
-- ============================================================================
-- Migration 072 missed zone_health. Also strip opinion_boost and
-- overextension_boost which were part of the old conditions scoring config.
-- ============================================================================

SET search_path TO public;

UPDATE trading_profiles
SET settings = settings
    #- '{qualification,zone_health}'
    #- '{qualification,opinion_boost}'
    #- '{qualification,overextension_boost}';
