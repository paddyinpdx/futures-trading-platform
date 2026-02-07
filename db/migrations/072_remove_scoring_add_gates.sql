-- ============================================================================
-- Migration 072: Remove scoring pipeline, prepare for toggleable gates
-- ============================================================================
-- Drops qualified_score column, its constraint, comment, and index from
-- trade_alert_qualifications. Strips scoring config keys from profile JSONB.
-- Gate settings are handled by Pydantic defaults (no DB seeding needed).
-- ============================================================================

SET search_path TO public;

-- 1. Drop the composite index that includes qualified_score
DROP INDEX IF EXISTS idx_trade_alert_qualifications_scores;

-- 2. Drop the CHECK constraint
ALTER TABLE trade_alert_qualifications
    DROP CONSTRAINT IF EXISTS trade_alert_confidences_qualified_score_check;

-- 3. Drop the column (also removes the COMMENT)
ALTER TABLE trade_alert_qualifications
    DROP COLUMN IF EXISTS qualified_score;

-- 4. Recreate index on raw_score only
CREATE INDEX idx_trade_alert_qualifications_raw_score
    ON trade_alert_qualifications (raw_score);

-- 5. Strip scoring config from all trading profiles
--    Remove: min_qualified_trade_alert_score, level_alignment, conditions
UPDATE trading_profiles
SET settings = settings
    #- '{qualification,min_qualified_trade_alert_score}'
    #- '{qualification,level_alignment}'
    #- '{qualification,conditions}';
