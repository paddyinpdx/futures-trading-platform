-- Migration 065: Merge level_context + proximity + level_weights → level_alignment
-- Unifies the former two-stage scoring (Level Context + Proximity) into a single
-- distance-weighted level alignment stage. See plans/qualification-pipeline-redesign.md.
--
-- Removes: qualification.level_context, qualification.proximity, qualification.level_weights
-- Adds:    qualification.level_alignment (with sensible defaults)

UPDATE trading_profiles
SET settings = jsonb_set(
    -- First remove the old keys
    (settings #- '{qualification,level_context}')
              #- '{qualification,proximity}'
              #- '{qualification,level_weights}',
    -- Then add the new unified config
    '{qualification,level_alignment}',
    '{"max_distance": 30.0, "aligned_bonus": 15, "opposing_penalty": -20, "max_bonus": 25, "max_penalty": -25}'::jsonb
)
WHERE settings->'qualification'->'level_context' IS NOT NULL
   OR settings->'qualification'->'proximity' IS NOT NULL
   OR settings->'qualification'->'level_weights' IS NOT NULL;
