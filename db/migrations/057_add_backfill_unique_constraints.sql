-- Add unique constraints for backfill idempotency
-- These constraints ensure that uploading the same data for different tickers
-- doesn't overwrite each other, and that duplicate records are properly handled.

-- First, remove any existing duplicates before creating unique indexes

-- levels: keep only the first record for each (ticker, source, name, created_at)
DELETE FROM levels a USING levels b
WHERE a.id > b.id
  AND a.ticker = b.ticker
  AND a.source = b.source
  AND a.name = b.name
  AND a.created_at = b.created_at;

-- zones: keep only the first record for each (ticker, name, created_at)
-- Note: zones table doesn't have a source column
DELETE FROM zones a USING zones b
WHERE a.id > b.id
  AND a.ticker = b.ticker
  AND a.name = b.name
  AND a.created_at = b.created_at;

-- conditions: keep only the first record for each (ticker, source, created_at)
DELETE FROM conditions a USING conditions b
WHERE a.id > b.id
  AND a.ticker = b.ticker
  AND a.source = b.source
  AND a.created_at = b.created_at;

-- level_alerts: keep only the first record for each (ticker, source, level_name, created_at)
DELETE FROM level_alerts a USING level_alerts b
WHERE a.id > b.id
  AND a.ticker = b.ticker
  AND a.source = b.source
  AND a.level_name = b.level_name
  AND a.created_at = b.created_at;

-- trade_alerts: keep only the first record for each (ticker, source, direction, price, created_at)
-- Must handle FK constraints: trades -> trade_alert_qualifications -> trade_alerts

-- First, find the duplicate alert IDs (those with higher id for same key)
-- Then delete trades that reference qualifications for those duplicate alerts
DELETE FROM trades
WHERE trade_alert_qualification_id IN (
    SELECT taq.id FROM trade_alert_qualifications taq
    WHERE taq.trade_alert_id IN (
        SELECT a.id FROM trade_alerts a
        JOIN trade_alerts b ON a.id > b.id
            AND a.ticker = b.ticker
            AND a.source = b.source
            AND a.direction = b.direction
            AND a.price = b.price
            AND a.created_at = b.created_at
    )
);

-- Then delete the qualifications for duplicate alerts
DELETE FROM trade_alert_qualifications
WHERE trade_alert_id IN (
    SELECT a.id FROM trade_alerts a
    JOIN trade_alerts b ON a.id > b.id
        AND a.ticker = b.ticker
        AND a.source = b.source
        AND a.direction = b.direction
        AND a.price = b.price
        AND a.created_at = b.created_at
);

-- Finally delete the duplicate alerts themselves
DELETE FROM trade_alerts a USING trade_alerts b
WHERE a.id > b.id
  AND a.ticker = b.ticker
  AND a.source = b.source
  AND a.direction = b.direction
  AND a.price = b.price
  AND a.created_at = b.created_at;

-- Now create unique indexes

-- levels: unique on (ticker, source, name, created_at)
-- A level like "prior_rth_high" for MES1 at a specific time should be unique
CREATE UNIQUE INDEX IF NOT EXISTS idx_levels_backfill_unique
ON levels (ticker, source, name, created_at);

-- zones: unique on (ticker, name, created_at)
-- Note: zones doesn't have a source column
-- A zone like "fvg_bullish" for MES1 at a specific time should be unique
CREATE UNIQUE INDEX IF NOT EXISTS idx_zones_backfill_unique
ON zones (ticker, name, created_at);

-- conditions: unique on (ticker, source, created_at)
-- Market conditions for a ticker at a specific time should be unique
CREATE UNIQUE INDEX IF NOT EXISTS idx_conditions_backfill_unique
ON conditions (ticker, source, created_at);

-- level_alerts: unique on (ticker, source, level_name, created_at)
-- A proximity alert for a specific level at a specific time should be unique
CREATE UNIQUE INDEX IF NOT EXISTS idx_level_alerts_backfill_unique
ON level_alerts (ticker, source, level_name, created_at);

-- trade_alerts: unique on (ticker, source, direction, price, created_at)
-- A trade alert at a specific price/direction/time should be unique
CREATE UNIQUE INDEX IF NOT EXISTS idx_trade_alerts_backfill_unique
ON trade_alerts (ticker, source, direction, price, created_at);
