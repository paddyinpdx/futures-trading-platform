-- Migration 091: Rename MPL source to POC, deduplicate, and drop VAH/VAL
--
-- Context: Automated Volume Profile POC replaces manual Market Profile Levels.
-- Only POC is retained; VAH and VAL are dropped from the system.
-- MPL indicator fired every 5-min bar, creating duplicate rows per day.
-- This migration deduplicates, drops unused levels, and renames the source.

SET search_path TO public;

-- Step 1: Delete duplicate MPL level rows, keeping the earliest per (ticker, name, date)
DELETE FROM levels
WHERE source = 'MPL'
AND id NOT IN (
    SELECT MIN(id)
    FROM levels
    WHERE source = 'MPL'
    GROUP BY ticker, name, created_at::date
);

-- Step 2: Drop VAH and VAL levels (no longer used)
DELETE FROM levels WHERE source = 'MPL' AND name IN ('vah', 'val');

-- Step 3: Rename remaining MPL POC rows to new source
UPDATE levels SET source = 'POC' WHERE source = 'MPL' AND name = 'poc';
