-- Migration: Extract TVIDs from tv_alert_message into dedicated columns
-- Eliminates fragile runtime string-parsing of pipe-delimited alert messages.

SET search_path TO public;

-- 1. Add columns
ALTER TABLE trade_alerts ADD COLUMN IF NOT EXISTS alert_tvid TEXT;
ALTER TABLE trade_alerts ADD COLUMN IF NOT EXISTS zone_tvid TEXT;
ALTER TABLE zones ADD COLUMN IF NOT EXISTS tvid TEXT;

-- 2. Backfill trade_alerts.alert_tvid (parts[1] when it's a 6-digit TVID)
UPDATE trade_alerts
SET alert_tvid = split_part(tv_alert_message, '|', 2)
WHERE alert_tvid IS NULL
  AND split_part(tv_alert_message, '|', 2) ~ '^\d{6}$';

-- 3. Backfill trade_alerts.zone_tvid (FVGREV only, last field when 6-digit)
UPDATE trade_alerts
SET zone_tvid = split_part(
    tv_alert_message, '|',
    array_length(string_to_array(tv_alert_message, '|'), 1)
)
WHERE zone_tvid IS NULL
  AND source = 'FVGREV'
  AND split_part(
      tv_alert_message, '|',
      array_length(string_to_array(tv_alert_message, '|'), 1)
  ) ~ '^\d{6}$';

-- 4. Backfill zones.tvid (parts[1] when it's a 6-digit TVID)
UPDATE zones
SET tvid = split_part(tv_alert_message, '|', 2)
WHERE tvid IS NULL
  AND tv_alert_message IS NOT NULL
  AND split_part(tv_alert_message, '|', 2) ~ '^\d{6}$';

-- 5. Index for zone lookups by TVID
CREATE INDEX IF NOT EXISTS idx_zones_tvid ON zones (tvid) WHERE tvid IS NOT NULL;
