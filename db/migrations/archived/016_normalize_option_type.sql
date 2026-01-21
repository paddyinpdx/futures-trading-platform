-- Migration: Normalize option_type to single-char lowercase ('c' or 'p')
--
-- The option_quotes table has inconsistent option_type values:
-- - 'c', 'p' (correct format - 13.8M rows)
-- - 'call', 'put' (from options/service.py - 1.9M rows)
--
-- This migration normalizes all values to 'c' or 'p'

-- Normalize 'call' -> 'c'
UPDATE option_quotes
SET option_type = 'c'
WHERE LOWER(option_type) = 'call';

-- Normalize 'put' -> 'p'
UPDATE option_quotes
SET option_type = 'p'
WHERE LOWER(option_type) = 'put';

-- Add a check constraint to prevent future inconsistency
ALTER TABLE option_quotes
ADD CONSTRAINT option_type_format
CHECK (option_type IN ('c', 'p'));
