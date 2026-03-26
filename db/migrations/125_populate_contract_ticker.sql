-- Migration 125: Populate contract_ticker on MNQ prices
--
-- Background: The backtester uses contract_ticker to compute the correct
-- rollover offset for each price row. Previously it inferred the contract
-- from dates (using roll_date as boundary), which was wrong for .c.0 data
-- (which switches at expiration_date, not roll_date).
--
-- This migration populates contract_ticker for all MNQ prices based on
-- verified contract switch boundaries from the actual price data.
--
-- MES is NOT populated here (not used in backtesting yet).
--
-- Run on prod via:
--   docker exec -i keryx-postgres-1 psql -U keryx < db/migrations/125_populate_contract_ticker.sql

SET search_path TO public;

BEGIN;

-- =========================================================================
-- 1. MNQ Databento prices (.c.0 continuous, switches at expiry Friday)
--
-- Boundaries verified from price data:
--   Z25: last tick 2025-12-19 06:29:55 PT (14:29:55 UTC)
--   H26: first tick 2025-12-21 15:00:00 PT (23:00:00 UTC)
--   H26: last Databento tick is 2026-03-16 (before M6 expiry Mar 20)
-- =========================================================================

-- MNQZ25: Nov 2, 2025 through Dec 19, 2025
UPDATE prices SET contract_ticker = 'MNQZ25'
WHERE ticker = 'MNQ' AND source = 'DATABENTO'
  AND contract_ticker IS NULL
  AND created_at < '2025-12-21 23:00:00+00';

-- MNQH26: Dec 21, 2025 through end of Databento data
UPDATE prices SET contract_ticker = 'MNQH26'
WHERE ticker = 'MNQ' AND source = 'DATABENTO'
  AND contract_ticker IS NULL
  AND created_at >= '2025-12-21 23:00:00+00';

-- =========================================================================
-- 2. MNQ IBKR prices (rolls at Sunday session open after roll Monday)
--
-- Boundaries verified from price data:
--   H26: last tick 2026-03-13 ~16:00 PT (Friday before roll weekend)
--   M6:  first tick 2026-03-15 15:00:04 PT (Sunday session open)
--   IBKR data starts 2026-02-23 (all H26 until the roll)
-- =========================================================================

-- MNQH26: Feb 23 through Friday Mar 13
UPDATE prices SET contract_ticker = 'MNQH26'
WHERE ticker = 'MNQ' AND source = 'IBKR'
  AND contract_ticker IS NULL
  AND created_at < '2026-03-15 22:50:00+00';

-- MNQM6: Mar 15 Sunday onward (some already tagged from live detection)
UPDATE prices SET contract_ticker = 'MNQM6'
WHERE ticker = 'MNQ' AND source = 'IBKR'
  AND contract_ticker IS NULL
  AND created_at >= '2026-03-15 22:50:00+00';

-- =========================================================================
-- 3. Delete contract-specific backfill records (MNQM2026)
--
-- These were created when TV indicators were temporarily on contract-specific
-- charts. They duplicate the base-ticker (MNQ) records and cause confusion.
-- =========================================================================

-- Delete qualifications referencing MNQM2026 trade alerts
DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
  SELECT id FROM trade_alerts WHERE ticker = 'MNQM2026'
);

-- Delete the trade alerts
DELETE FROM trade_alerts WHERE ticker = 'MNQM2026';

-- Delete levels
DELETE FROM levels WHERE ticker = 'MNQM2026';

-- Delete zones
DELETE FROM zones WHERE ticker = 'MNQM2026';

-- =========================================================================
-- 4. MES Databento prices (Dec 2025+, .c.0 switches at expiry Friday)
--
-- Pre-Dec 2025 Databento data remains NULL (not used in backtesting).
-- =========================================================================

-- MESZ25: Dec 1 through Dec 19, 2025
UPDATE prices SET contract_ticker = 'MESZ25'
WHERE ticker = 'MES' AND source = 'DATABENTO'
  AND contract_ticker IS NULL
  AND created_at >= '2025-12-01 00:00:00+00'
  AND created_at < '2025-12-21 23:00:00+00';

-- MESH26: Dec 21, 2025 through end of Databento data
UPDATE prices SET contract_ticker = 'MESH26'
WHERE ticker = 'MES' AND source = 'DATABENTO'
  AND contract_ticker IS NULL
  AND created_at >= '2025-12-21 23:00:00+00';

-- =========================================================================
-- 5. MES IBKR prices (rolls at Sunday session open after roll Monday)
-- =========================================================================

-- MESH26: Feb 23 through Friday Mar 13
UPDATE prices SET contract_ticker = 'MESH26'
WHERE ticker = 'MES' AND source = 'IBKR'
  AND contract_ticker IS NULL
  AND created_at < '2026-03-15 22:50:00+00';

-- MESM6: Mar 15 Sunday onward
UPDATE prices SET contract_ticker = 'MESM6'
WHERE ticker = 'MES' AND source = 'IBKR'
  AND contract_ticker IS NULL
  AND created_at >= '2026-03-15 22:50:00+00';

-- =========================================================================
-- 6. MES Schwab + TV-PRICE (all within H26 period)
-- =========================================================================

UPDATE prices SET contract_ticker = 'MESH26'
WHERE ticker = 'MES' AND source IN ('SCHWAB', 'TV-PRICE')
  AND contract_ticker IS NULL;

COMMIT;

-- =========================================================================
-- Verification queries (run after to confirm)
-- =========================================================================

-- MNQ: should show zero NULLs
SELECT source, contract_ticker, count(*),
       min(created_at)::date as first, max(created_at)::date as last
FROM prices WHERE ticker = 'MNQ'
GROUP BY source, contract_ticker ORDER BY source, first;

-- MES: should show NULLs only for pre-Dec 2025 Databento
SELECT source, contract_ticker, count(*),
       min(created_at)::date as first, max(created_at)::date as last
FROM prices WHERE ticker = 'MES'
GROUP BY source, contract_ticker ORDER BY source, first;

-- Should show zero rows:
SELECT 'trade_alerts' as tbl, count(*) FROM trade_alerts WHERE ticker = 'MNQM2026'
UNION ALL SELECT 'levels', count(*) FROM levels WHERE ticker = 'MNQM2026'
UNION ALL SELECT 'zones', count(*) FROM zones WHERE ticker = 'MNQM2026';
