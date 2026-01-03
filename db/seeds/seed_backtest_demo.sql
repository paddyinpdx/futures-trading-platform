-- ============================================================================
-- DEMO BACKTEST DATA - For Testing Backtest UI
-- ============================================================================
-- Creates realistic demo data for 3 trading days:
--   Dec 18, 2025 - Trending up day (good performance, 8W/2L)
--   Dec 17, 2025 - Choppy day (mixed results, 5W/5L)
--   Dec 16, 2025 - Runner mode showcase (one big winner)
--
-- Usage:
--   docker exec -i keryx-postgres psql -U keryx -d keryx < apps/postgres/seed_backtest_demo.sql
-- ============================================================================

-- Clear existing demo data for these dates (delete trades first to avoid FK constraint)
DELETE FROM trades WHERE opened_at::date IN ('2025-12-18', '2025-12-17', '2025-12-16');
DELETE FROM alerts WHERE timestamp::date IN ('2025-12-18', '2025-12-17', '2025-12-16');
DELETE FROM price_snapshots WHERE timestamp::date IN ('2025-12-18', '2025-12-17', '2025-12-16');
DELETE FROM levels WHERE timestamp::date IN ('2025-12-18', '2025-12-17', '2025-12-16');
DELETE FROM zones WHERE timestamp::date IN ('2025-12-18', '2025-12-17', '2025-12-16');

-- ============================================================================
-- DEC 18, 2025 - TRENDING UP DAY (Good Performance)
-- ============================================================================

-- Price snapshots (trending up from 6830 → 6845)
INSERT INTO price_snapshots (ticker, price, source, timestamp) VALUES
  ('SPX', 6830.00, 'indicator', '2025-12-18 06:30:00-08'),
  ('SPX', 6831.50, 'indicator', '2025-12-18 06:35:00-08'),
  ('SPX', 6833.00, 'indicator', '2025-12-18 06:40:00-08'),
  ('SPX', 6834.25, 'indicator', '2025-12-18 06:45:00-08'),
  ('SPX', 6835.50, 'indicator', '2025-12-18 06:50:00-08'),
  ('SPX', 6836.00, 'indicator', '2025-12-18 07:00:00-08'),
  ('SPX', 6837.50, 'indicator', '2025-12-18 07:15:00-08'),
  ('SPX', 6838.75, 'indicator', '2025-12-18 07:30:00-08'),
  ('SPX', 6840.00, 'indicator', '2025-12-18 07:45:00-08'),
  ('SPX', 6841.25, 'indicator', '2025-12-18 08:00:00-08'),
  ('SPX', 6842.50, 'indicator', '2025-12-18 08:15:00-08'),
  ('SPX', 6843.00, 'indicator', '2025-12-18 08:30:00-08'),
  ('SPX', 6844.50, 'indicator', '2025-12-18 08:45:00-08'),
  ('SPX', 6845.00, 'indicator', '2025-12-18 09:00:00-08'),
  ('SPX', 6845.50, 'indicator', '2025-12-18 09:15:00-08'),
  ('SPX', 6846.00, 'indicator', '2025-12-18 09:30:00-08'),
  ('SPX', 6845.75, 'indicator', '2025-12-18 09:45:00-08'),
  ('SPX', 6846.50, 'indicator', '2025-12-18 10:00:00-08'),
  ('SPX', 6847.00, 'indicator', '2025-12-18 10:15:00-08'),
  ('SPX', 6846.25, 'indicator', '2025-12-18 10:30:00-08'),
  ('SPX', 6845.50, 'indicator', '2025-12-18 10:45:00-08'),
  ('SPX', 6844.75, 'indicator', '2025-12-18 11:00:00-08'),
  ('SPX', 6845.00, 'indicator', '2025-12-18 11:15:00-08'),
  ('SPX', 6845.50, 'indicator', '2025-12-18 11:30:00-08'),
  ('SPX', 6846.00, 'indicator', '2025-12-18 11:45:00-08'),
  ('SPX', 6845.75, 'indicator', '2025-12-18 12:00:00-08'),
  ('SPX', 6845.25, 'indicator', '2025-12-18 12:15:00-08'),
  ('SPX', 6844.50, 'indicator', '2025-12-18 12:30:00-08'),
  ('SPX', 6844.00, 'indicator', '2025-12-18 12:45:00-08'),
  ('SPX', 6843.50, 'indicator', '2025-12-18 12:58:00-08');

-- Signal alerts (10 signals, mostly bullish on uptrend)
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 85, 6833.00, 'signal', '2025-12-18 06:40:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 82, 6837.50, 'signal', '2025-12-18 07:15:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 72, 6840.00, 'signal', '2025-12-18 07:45:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 88, 6842.50, 'signal', '2025-12-18 08:15:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 90, 6844.50, 'signal', '2025-12-18 08:45:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 78, 6846.00, 'signal', '2025-12-18 09:30:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 75, 6847.00, 'signal', '2025-12-18 10:15:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 83, 6845.50, 'signal', '2025-12-18 10:45:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 86, 6845.00, 'signal', '2025-12-18 11:15:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 80, 6846.00, 'signal', '2025-12-18 11:45:00-08');

-- Levels (VWAP trending up with price)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1!', 'vwap', 6835.00, 'tradingview', 'VWAP', '2025-12-18 06:30:00-08'),
  ('MES1!', 'vwap', 6838.00, 'tradingview', 'VWAP', '2025-12-18 08:00:00-08'),
  ('MES1!', 'vwap', 6841.00, 'tradingview', 'VWAP', '2025-12-18 10:00:00-08'),
  ('MES1!', 'poc', 6837.00, 'tradingview', 'POC', '2025-12-18 06:30:00-08'),
  ('MES1!', 'settlement', 6828.50, 'tradingview', 'Settlement', '2025-12-18 06:30:00-08'),
  ('MES1!', 'on_high', 6832.00, 'tradingview', 'ON High', '2025-12-18 06:30:00-08'),
  ('MES1!', 'on_low', 6825.00, 'tradingview', 'ON Low', '2025-12-18 06:30:00-08');

-- FVG zones (demand zone at 6830, supply at 6848)
INSERT INTO zones (ticker, name, top_price, bottom_price, timestamp) VALUES
  ('MES1!', 'demand', 6832.00, 6828.00, '2025-12-18 06:30:00-08'),
  ('MES1!', 'supply', 6850.00, 6847.00, '2025-12-18 09:00:00-08');

-- ============================================================================
-- DEC 17, 2025 - CHOPPY DAY (Mixed Results)
-- ============================================================================

-- Price snapshots (choppy, range-bound 6835 → 6840 → 6835)
INSERT INTO price_snapshots (ticker, price, source, timestamp) VALUES
  ('SPX', 6835.00, 'indicator', '2025-12-17 06:30:00-08'),
  ('SPX', 6837.00, 'indicator', '2025-12-17 06:45:00-08'),
  ('SPX', 6834.50, 'indicator', '2025-12-17 07:00:00-08'),
  ('SPX', 6836.00, 'indicator', '2025-12-17 07:15:00-08'),
  ('SPX', 6838.50, 'indicator', '2025-12-17 07:30:00-08'),
  ('SPX', 6840.00, 'indicator', '2025-12-17 07:45:00-08'),
  ('SPX', 6838.00, 'indicator', '2025-12-17 08:00:00-08'),
  ('SPX', 6836.50, 'indicator', '2025-12-17 08:15:00-08'),
  ('SPX', 6839.00, 'indicator', '2025-12-17 08:30:00-08'),
  ('SPX', 6841.00, 'indicator', '2025-12-17 08:45:00-08'),
  ('SPX', 6839.50, 'indicator', '2025-12-17 09:00:00-08'),
  ('SPX', 6837.00, 'indicator', '2025-12-17 09:15:00-08'),
  ('SPX', 6838.50, 'indicator', '2025-12-17 09:30:00-08'),
  ('SPX', 6840.00, 'indicator', '2025-12-17 09:45:00-08'),
  ('SPX', 6838.00, 'indicator', '2025-12-17 10:00:00-08'),
  ('SPX', 6836.00, 'indicator', '2025-12-17 10:15:00-08'),
  ('SPX', 6837.50, 'indicator', '2025-12-17 10:30:00-08'),
  ('SPX', 6839.00, 'indicator', '2025-12-17 10:45:00-08'),
  ('SPX', 6837.00, 'indicator', '2025-12-17 11:00:00-08'),
  ('SPX', 6835.50, 'indicator', '2025-12-17 11:15:00-08'),
  ('SPX', 6836.00, 'indicator', '2025-12-17 11:30:00-08'),
  ('SPX', 6837.50, 'indicator', '2025-12-17 11:45:00-08'),
  ('SPX', 6836.00, 'indicator', '2025-12-17 12:00:00-08'),
  ('SPX', 6835.00, 'indicator', '2025-12-17 12:15:00-08'),
  ('SPX', 6836.50, 'indicator', '2025-12-17 12:30:00-08'),
  ('SPX', 6835.50, 'indicator', '2025-12-17 12:45:00-08'),
  ('SPX', 6835.00, 'indicator', '2025-12-17 12:58:00-08');

-- Signal alerts (12 signals, mixed directions - choppy)
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 80, 6835.00, 'signal', '2025-12-17 06:30:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 76, 6837.00, 'signal', '2025-12-17 06:45:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 78, 6834.50, 'signal', '2025-12-17 07:00:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 82, 6838.50, 'signal', '2025-12-17 07:30:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 85, 6840.00, 'signal', '2025-12-17 07:45:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 79, 6838.00, 'signal', '2025-12-17 08:00:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 74, 6839.00, 'signal', '2025-12-17 08:30:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 81, 6841.00, 'signal', '2025-12-17 08:45:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 77, 6837.00, 'signal', '2025-12-17 09:15:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 73, 6840.00, 'signal', '2025-12-17 09:45:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 79, 6836.00, 'signal', '2025-12-17 10:15:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 75, 6839.00, 'signal', '2025-12-17 10:45:00-08');

-- Levels (flat range, VWAP in middle)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1!', 'vwap', 6837.50, 'tradingview', 'VWAP', '2025-12-17 06:30:00-08'),
  ('MES1!', 'vwap', 6838.00, 'tradingview', 'VWAP', '2025-12-17 10:00:00-08'),
  ('MES1!', 'poc', 6838.00, 'tradingview', 'POC', '2025-12-17 06:30:00-08'),
  ('MES1!', 'settlement', 6835.00, 'tradingview', 'Settlement', '2025-12-17 06:30:00-08'),
  ('MES1!', 'on_high', 6842.00, 'tradingview', 'ON High', '2025-12-17 06:30:00-08'),
  ('MES1!', 'on_low', 6833.00, 'tradingview', 'ON Low', '2025-12-17 06:30:00-08');

-- FVG zones (tight range, support at 6834, resistance at 6841)
INSERT INTO zones (ticker, name, top_price, bottom_price, timestamp) VALUES
  ('MES1!', 'demand', 6835.00, 6833.00, '2025-12-17 06:30:00-08'),
  ('MES1!', 'supply', 6842.00, 6840.00, '2025-12-17 07:00:00-08');

-- ============================================================================
-- DEC 16, 2025 - RUNNER MODE SHOWCASE (One Big Winner)
-- ============================================================================

-- Price snapshots (strong trend 6825 → 6850)
INSERT INTO price_snapshots (ticker, price, source, timestamp) VALUES
  ('SPX', 6825.00, 'indicator', '2025-12-16 06:30:00-08'),
  ('SPX', 6826.50, 'indicator', '2025-12-16 06:40:00-08'),
  ('SPX', 6828.00, 'indicator', '2025-12-16 06:50:00-08'),
  ('SPX', 6830.00, 'indicator', '2025-12-16 07:00:00-08'),
  ('SPX', 6832.50, 'indicator', '2025-12-16 07:10:00-08'),
  ('SPX', 6835.00, 'indicator', '2025-12-16 07:20:00-08'),
  ('SPX', 6837.50, 'indicator', '2025-12-16 07:30:00-08'),
  ('SPX', 6840.00, 'indicator', '2025-12-16 07:45:00-08'),
  ('SPX', 6842.50, 'indicator', '2025-12-16 08:00:00-08'),
  ('SPX', 6845.00, 'indicator', '2025-12-16 08:15:00-08'),
  ('SPX', 6847.00, 'indicator', '2025-12-16 08:30:00-08'),
  ('SPX', 6849.50, 'indicator', '2025-12-16 08:45:00-08'),
  ('SPX', 6851.00, 'indicator', '2025-12-16 09:00:00-08'),
  ('SPX', 6850.00, 'indicator', '2025-12-16 09:15:00-08'),
  ('SPX', 6848.50, 'indicator', '2025-12-16 09:30:00-08'),
  ('SPX', 6850.00, 'indicator', '2025-12-16 09:45:00-08'),
  ('SPX', 6851.50, 'indicator', '2025-12-16 10:00:00-08'),
  ('SPX', 6850.50, 'indicator', '2025-12-16 10:15:00-08'),
  ('SPX', 6849.00, 'indicator', '2025-12-16 10:30:00-08'),
  ('SPX', 6850.00, 'indicator', '2025-12-16 10:45:00-08'),
  ('SPX', 6851.00, 'indicator', '2025-12-16 11:00:00-08'),
  ('SPX', 6850.50, 'indicator', '2025-12-16 11:15:00-08'),
  ('SPX', 6849.50, 'indicator', '2025-12-16 11:30:00-08'),
  ('SPX', 6850.00, 'indicator', '2025-12-16 11:45:00-08'),
  ('SPX', 6849.00, 'indicator', '2025-12-16 12:00:00-08'),
  ('SPX', 6848.50, 'indicator', '2025-12-16 12:15:00-08'),
  ('SPX', 6849.00, 'indicator', '2025-12-16 12:30:00-08'),
  ('SPX', 6848.00, 'indicator', '2025-12-16 12:45:00-08'),
  ('SPX', 6847.50, 'indicator', '2025-12-16 12:58:00-08');

-- Signal alerts (5 signals, early bullish signal = big winner)
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 92, 6828.00, 'signal', '2025-12-16 06:50:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 88, 6835.00, 'signal', '2025-12-16 07:20:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 85, 6842.50, 'signal', '2025-12-16 08:00:00-08'),
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 70, 6850.00, 'signal', '2025-12-16 09:15:00-08'),
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 76, 6849.00, 'signal', '2025-12-16 10:30:00-08');

-- Levels (strong uptrend, VWAP trailing)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1!', 'vwap', 6828.00, 'tradingview', 'VWAP', '2025-12-16 06:30:00-08'),
  ('MES1!', 'vwap', 6835.00, 'tradingview', 'VWAP', '2025-12-16 08:00:00-08'),
  ('MES1!', 'vwap', 6842.00, 'tradingview', 'VWAP', '2025-12-16 10:00:00-08'),
  ('MES1!', 'poc', 6830.00, 'tradingview', 'POC', '2025-12-16 06:30:00-08'),
  ('MES1!', 'settlement', 6820.00, 'tradingview', 'Settlement', '2025-12-16 06:30:00-08'),
  ('MES1!', 'on_high', 6826.00, 'tradingview', 'ON High', '2025-12-16 06:30:00-08'),
  ('MES1!', 'on_low', 6818.00, 'tradingview', 'ON Low', '2025-12-16 06:30:00-08');

-- FVG zones (demand zone early, no supply zone hit)
INSERT INTO zones (ticker, name, top_price, bottom_price, timestamp) VALUES
  ('MES1!', 'demand', 6827.00, 6823.00, '2025-12-16 06:30:00-08'),
  ('MES1!', 'demand', 6832.00, 6829.00, '2025-12-16 07:00:00-08');

-- ============================================================================
-- SUMMARY
-- ============================================================================
-- Demo data created for:
--   ✅ Dec 18, 2025 - 10 signals, 30 price points (trending up)
--   ✅ Dec 17, 2025 - 12 signals, 27 price points (choppy)
--   ✅ Dec 16, 2025 -  5 signals, 29 price points (strong trend)
--
-- You can now run backtests on these dates!
-- ============================================================================
