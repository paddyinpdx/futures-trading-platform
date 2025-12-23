-- Migration 006: Make confidence column nullable
-- The confidence column is now deprecated in favor of confidence_id
-- This migration removes the NOT NULL constraint to allow legacy code to work

ALTER TABLE trades ALTER COLUMN confidence DROP NOT NULL;
