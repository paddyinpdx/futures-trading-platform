-- Migration 013: Add qualification trace for flowchart visualization
-- Stores the step-by-step decision-making process for each signal qualification

ALTER TABLE confidences
ADD COLUMN qualification_trace JSONB;

COMMENT ON COLUMN confidences.qualification_trace IS 'Flowchart trace showing step-by-step qualification process (nodes, path, metadata)';

-- Create index for querying trace data
CREATE INDEX idx_confidences_trace ON confidences USING GIN (qualification_trace);
