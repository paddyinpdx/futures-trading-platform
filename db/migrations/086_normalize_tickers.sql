-- Normalize tickers: MES1 → MES, MNQ1 → MNQ
-- TradingView "1" suffix (front-month continuous) has no domain meaning.
SET search_path TO public;

BEGIN;

-- 9 tables with ticker columns
UPDATE trade_alerts SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE trade_alerts SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

UPDATE levels SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE levels SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

UPDATE zones SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE zones SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

UPDATE conditions SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE conditions SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

UPDATE gaps SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE gaps SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

UPDATE prices SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE prices SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

UPDATE level_alerts SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE level_alerts SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

UPDATE trades SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE trades SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

UPDATE backtest_runs SET ticker = 'MES' WHERE ticker = 'MES1';
UPDATE backtest_runs SET ticker = 'MNQ' WHERE ticker = 'MNQ1';

-- Trading profiles JSONB: update position.ticker inside settings
UPDATE trading_profiles
SET settings = jsonb_set(settings, '{position,ticker}', '"MES"')
WHERE settings->'position'->>'ticker' = 'MES1';

UPDATE trading_profiles
SET settings = jsonb_set(settings, '{position,ticker}', '"MNQ"')
WHERE settings->'position'->>'ticker' = 'MNQ1';

COMMIT;
