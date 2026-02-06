-- ============================================================================
-- REMOVE HARD REJECTIONS FROM TRADING PROFILES
-- ============================================================================
-- Hard rejection (Stage 7a) was a binary kill: if ANY level was within 2 pts
-- of an opposing direction, the trade was instantly killed regardless of score,
-- level importance, or freshness. This contradicted Level Alignment (Stage 1)
-- which carefully weights levels.
--
-- Fix: Remove hard_rejections config and widen level_alignment.max_penalty
-- from -25 to -50, letting the existing alignment formula do the blocking
-- via the min_score gate (65).
--
-- MUST RUN BEFORE code deploy — QualificationSettings has extra="forbid",
-- so stale hard_rejections key would crash the app.
--
-- Usage:
--   docker exec -i keryx-postgres psql -U keryx -d keryx < db/migrations/070_remove_hard_rejections.sql
-- ============================================================================

-- Strip hard_rejections and update max_penalty in all profiles
UPDATE trading_profiles
SET settings = jsonb_set(
    settings #- '{qualification,hard_rejections}',
    '{qualification,level_alignment,max_penalty}',
    '-50'
)
WHERE settings->'qualification'->'hard_rejections' IS NOT NULL;

-- Also clean up stale fields that were removed from schema but never cleaned from DB:
-- 1. fvg.in_zone_bonus (removed in Zone Health migration)
UPDATE trading_profiles
SET settings = settings #- '{qualification,fvg}'
WHERE settings->'qualification'->'fvg' IS NOT NULL;

-- 2. Stale threshold fields from opinion_boost and overextension_boost
UPDATE trading_profiles
SET settings = settings
    #- '{qualification,conditions,opinion_boost,prime_threshold}'
    #- '{qualification,conditions,opinion_boost,developing_threshold}'
    #- '{qualification,conditions,opinion_boost,weak_threshold}'
    #- '{qualification,conditions,overextension_boost,extreme_threshold}'
    #- '{qualification,conditions,overextension_boost,high_threshold}'
WHERE settings->'qualification'->'conditions'->'opinion_boost'->'prime_threshold' IS NOT NULL
   OR settings->'qualification'->'conditions'->'overextension_boost'->'extreme_threshold' IS NOT NULL;

-- Verify
SELECT name,
       settings->'qualification'->'hard_rejections' AS hard_rejections,
       settings->'qualification'->'level_alignment'->'max_penalty' AS max_penalty,
       settings->'qualification'->'fvg' AS fvg
FROM trading_profiles;
