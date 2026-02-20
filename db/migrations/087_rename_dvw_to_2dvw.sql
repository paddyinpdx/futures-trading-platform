-- Migration: Rename DVW → 2DVW source and dvw_2d → 2dvw level name
-- The DVW indicator only provides a 2-day VWAP, so "2DVW" is self-describing.

SET search_path TO public;

-- Rename the primary level
UPDATE levels SET source = '2DVW', name = '2dvw' WHERE source = 'DVW' AND name = 'dvw_2d';

-- Clean up old 1D/3D rows that are no longer produced
DELETE FROM levels WHERE source = 'DVW' AND name IN ('dvw_1d', 'dvw_3d');

-- Catch any remaining DVW source rows
UPDATE levels SET source = '2DVW' WHERE source = 'DVW';
