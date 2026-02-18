-- Migration: Rename "signal" key to "alert" in qualification_trace JSONB
-- Aligns with project convention: "trade alert" not "signal"

SET search_path TO public;

BEGIN;

-- Rename the "signal" key to "alert" in all qualification_trace JSONB values
UPDATE trade_alert_qualifications
SET qualification_trace = (qualification_trace - 'signal') || jsonb_build_object('alert', qualification_trace -> 'signal')
WHERE qualification_trace ? 'signal';

COMMIT;
