-- ============================================================================
-- Drop level_congestion gate from stored profiles
-- ============================================================================
-- Removes the now-defunct Level Congestion qualification gate:
-- 1. Strip qualification.gates.level_congestion from trading_profiles.settings
-- 2. Strip stored congestion_levels payload from trade_alert_qualifications
--    (the per-skip detail surfaced in the UI when LC blocked an alert)
--
-- TradeGatesSettings uses extra="ignore" so existing rows already load without
-- the gate, but cleaning the JSONB keeps stored data matching the supported
-- shape and avoids confusing future inspection.
-- ============================================================================

SET search_path TO public;

BEGIN;

UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{qualification,gates}',
    (settings #> '{qualification,gates}') - 'level_congestion',
    false
)
WHERE settings #> '{qualification,gates,level_congestion}' IS NOT NULL;

UPDATE trade_alert_qualifications
SET qualification_details = qualification_details - 'congestion_levels'
WHERE qualification_details ? 'congestion_levels';

COMMIT;
