-- Migration 099: Rename conviction_fading gate → opposing_conviction in trading profile settings
--
-- The gate concept is "check that the opposing side's conviction is weakening before entering."
-- Old name "conviction_fading" caused confusing double-negatives in UI and TTS.

SET search_path TO public;

UPDATE trading_profiles
SET settings = jsonb_set(
    settings #- '{qualification,gates,conviction_fading}',
    '{qualification,gates,opposing_conviction}',
    settings #> '{qualification,gates,conviction_fading}'
)
WHERE settings #> '{qualification,gates,conviction_fading}' IS NOT NULL;
