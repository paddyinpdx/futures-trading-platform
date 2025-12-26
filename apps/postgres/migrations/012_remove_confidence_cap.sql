-- Migration 012: Remove upper bound cap on confidence scores
-- Allow confidence scores to exceed 100 when boosted by signal qualification

-- Drop existing constraints on confidences table
ALTER TABLE confidences
    DROP CONSTRAINT IF EXISTS confidences_raw_score_check,
    DROP CONSTRAINT IF EXISTS confidences_qualified_score_check;

-- Add new constraints with no upper bound
ALTER TABLE confidences
    ADD CONSTRAINT confidences_raw_score_check CHECK (raw_score >= 0),
    ADD CONSTRAINT confidences_qualified_score_check CHECK (qualified_score >= 0);

COMMENT ON CONSTRAINT confidences_raw_score_check ON confidences IS 'Raw score must be non-negative (no upper limit)';
COMMENT ON CONSTRAINT confidences_qualified_score_check ON confidences IS 'Qualified score must be non-negative (no upper limit)';
