-- Migration: Drop reports feature
-- Removes daily_reports table (no longer used)

SET search_path TO public;

DROP TABLE IF EXISTS daily_reports CASCADE;
