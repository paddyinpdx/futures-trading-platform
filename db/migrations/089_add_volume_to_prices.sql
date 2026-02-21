-- Add volume column to prices table for local VWAP computation.
-- Nullable: existing rows get NULL, new rows from Databento/IBKR populate it.
SET search_path TO public;

ALTER TABLE prices ADD COLUMN volume integer;
