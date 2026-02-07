-- Migration 074: Add new condition metrics for qualification gates
-- Adds ADX exhaustion, choppiness index, and conviction fading fields

SET search_path TO public;

ALTER TABLE conditions ADD COLUMN adx numeric(5,2);
ALTER TABLE conditions ADD COLUMN adx_exhausted boolean;
ALTER TABLE conditions ADD COLUMN choppiness numeric(5,2);
ALTER TABLE conditions ADD COLUMN bull_conviction_fading boolean;
ALTER TABLE conditions ADD COLUMN bear_conviction_fading boolean;

ALTER TABLE conditions ADD CONSTRAINT check_adx CHECK (adx >= 0);
ALTER TABLE conditions ADD CONSTRAINT check_choppiness CHECK (choppiness >= 0 AND choppiness <= 100);
