-- Migration 013: Remove '!' from all ticker symbols in database
-- Ensures consistent ticker storage without exclamation marks

-- Update levels table
UPDATE levels
SET ticker = REPLACE(ticker, '!', '')
WHERE ticker LIKE '%!%';

-- Update zones table
UPDATE zones
SET ticker = REPLACE(ticker, '!', '')
WHERE ticker LIKE '%!%';

-- Update underlying_prices table
UPDATE underlying_prices
SET ticker = REPLACE(ticker, '!', '')
WHERE ticker LIKE '%!%';

-- Update trades table
UPDATE trades
SET ticker = REPLACE(ticker, '!', '')
WHERE ticker LIKE '%!%';

-- Update alerts table
UPDATE alerts
SET ticker = REPLACE(ticker, '!', '')
WHERE ticker LIKE '%!%';

-- Update positions table (if ticker column exists)
-- Note: positions table stores ticker in trade relationship, may not need update

-- Display summary of changes
SELECT 'Cleaned tickers in levels table' as action,
       COUNT(*) as affected_rows
FROM levels
WHERE ticker NOT LIKE '%!%';

SELECT 'Cleaned tickers in zones table' as action,
       COUNT(*) as affected_rows
FROM zones
WHERE ticker NOT LIKE '%!%';

SELECT 'Cleaned tickers in underlying_prices table' as action,
       COUNT(*) as affected_rows
FROM underlying_prices
WHERE ticker NOT LIKE '%!%';

SELECT 'Cleaned tickers in trades table' as action,
       COUNT(*) as affected_rows
FROM trades
WHERE ticker NOT LIKE '%!%';

SELECT 'Cleaned tickers in alerts table' as action,
       COUNT(*) as affected_rows
FROM alerts
WHERE ticker NOT LIKE '%!%';

-- Verify no exclamation marks remain
SELECT 'Remaining tickers with ! in levels' as check,
       COUNT(*) as count
FROM levels
WHERE ticker LIKE '%!%';

SELECT 'Remaining tickers with ! in zones' as check,
       COUNT(*) as count
FROM zones
WHERE ticker LIKE '%!%';

SELECT 'Remaining tickers with ! in underlying_prices' as check,
       COUNT(*) as count
FROM underlying_prices
WHERE ticker LIKE '%!%';

SELECT 'Remaining tickers with ! in trades' as check,
       COUNT(*) as count
FROM trades
WHERE ticker LIKE '%!%';

SELECT 'Remaining tickers with ! in alerts' as check,
       COUNT(*) as count
FROM alerts
WHERE ticker LIKE '%!%';
