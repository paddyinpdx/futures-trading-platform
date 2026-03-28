-- Rename backfill_history.notes to filename to store the uploaded CSV filename
SET search_path TO public;

ALTER TABLE backfill_history RENAME COLUMN notes TO filename;
