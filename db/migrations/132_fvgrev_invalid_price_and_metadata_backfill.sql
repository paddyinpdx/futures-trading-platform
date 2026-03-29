-- Migration: Add fvgrev_invalid_price column, delete FVGMO alerts
-- Metadata backfill is handled by a Python script (parse formats too complex for SQL).

SET search_path TO public;

-- 1. Add fvgrev_invalid_price column
ALTER TABLE trade_alerts ADD COLUMN IF NOT EXISTS fvgrev_invalid_price NUMERIC;

-- 2. Backfill fvgrev_invalid_price from tv_alert_message for FVGREV alerts
-- Format with TVID:    FVGREV|TVID|ticker|dir|entry|reason|EXTREME|zone_low|zone_high|time|zone_tvid
-- Format without TVID:  FVGREV|ticker|dir|entry|reason|EXTREME|zone_low|zone_high|time
-- Extreme is at position 7 (with TVID) or 6 (without TVID)
UPDATE trade_alerts
SET fvgrev_invalid_price = CASE
    WHEN split_part(tv_alert_message, '|', 2) ~ '^\d{6}$'
    THEN split_part(tv_alert_message, '|', 7)::numeric
    ELSE split_part(tv_alert_message, '|', 6)::numeric
END
WHERE source = 'FVGREV'
  AND fvgrev_invalid_price IS NULL
  AND tv_alert_message IS NOT NULL
  AND array_length(string_to_array(tv_alert_message, '|'), 1) >= 8;

-- 3. Delete FVGMO (deprecated) — cascade through FK chain
DELETE FROM trade_exits WHERE trade_id IN (
    SELECT t.id FROM trades t
    JOIN trade_alert_qualifications taq ON t.trade_alert_qualification_id = taq.id
    JOIN trade_alerts ta ON taq.trade_alert_id = ta.id
    WHERE ta.source = 'FVGMO'
);
DELETE FROM trade_logs WHERE trade_id IN (
    SELECT t.id FROM trades t
    JOIN trade_alert_qualifications taq ON t.trade_alert_qualification_id = taq.id
    JOIN trade_alerts ta ON taq.trade_alert_id = ta.id
    WHERE ta.source = 'FVGMO'
);
DELETE FROM trades WHERE trade_alert_qualification_id IN (
    SELECT taq.id FROM trade_alert_qualifications taq
    JOIN trade_alerts ta ON taq.trade_alert_id = ta.id
    WHERE ta.source = 'FVGMO'
);
DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
    SELECT id FROM trade_alerts WHERE source = 'FVGMO'
);
DELETE FROM trade_alerts WHERE source = 'FVGMO';
