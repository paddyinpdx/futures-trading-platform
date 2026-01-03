-- ============================================================================
-- QUALIFIED BACKTEST DEMO DATA - Triggers All Signal Qualification Rules
-- ============================================================================
-- Creates demo data for Dec 10, 2025 with signals positioned to trigger:
--   - bias_aligned / bias_opposed
--   - near_support / near_resistance / into_resistance / into_support
--   - confluence bonuses
--   - FVG zone alignments
--
-- This data is specifically designed to showcase Tag Performance Analysis
-- ============================================================================

-- Clear existing data for Dec 10
DELETE FROM trades WHERE opened_at::date = '2025-12-10';
DELETE FROM alerts WHERE timestamp::date = '2025-12-10';
DELETE FROM price_snapshots WHERE timestamp::date = '2025-12-10';
DELETE FROM levels WHERE timestamp::date = '2025-12-10';
DELETE FROM zones WHERE timestamp::date = '2025-12-10';

-- ============================================================================
-- PRICE SNAPSHOTS (SPX trending from 6825 → 6845)
-- ============================================================================
INSERT INTO price_snapshots (ticker, price, source, timestamp) VALUES
  ('SPX', 6825.00, 'indicator', '2025-12-10 06:30:00-08'),
  ('SPX', 6827.00, 'indicator', '2025-12-10 06:45:00-08'),
  ('SPX', 6829.00, 'indicator', '2025-12-10 07:00:00-08'),
  ('SPX', 6831.00, 'indicator', '2025-12-10 07:15:00-08'),
  ('SPX', 6833.00, 'indicator', '2025-12-10 07:30:00-08'),
  ('SPX', 6835.00, 'indicator', '2025-12-10 07:45:00-08'),
  ('SPX', 6837.00, 'indicator', '2025-12-10 08:00:00-08'),
  ('SPX', 6839.00, 'indicator', '2025-12-10 08:15:00-08'),
  ('SPX', 6841.00, 'indicator', '2025-12-10 08:30:00-08'),
  ('SPX', 6843.00, 'indicator', '2025-12-10 08:45:00-08'),
  ('SPX', 6845.00, 'indicator', '2025-12-10 09:00:00-08'),
  ('SPX', 6844.00, 'indicator', '2025-12-10 09:15:00-08'),
  ('SPX', 6843.00, 'indicator', '2025-12-10 09:30:00-08'),
  ('SPX', 6844.00, 'indicator', '2025-12-10 09:45:00-08'),
  ('SPX', 6845.00, 'indicator', '2025-12-10 10:00:00-08'),
  ('SPX', 6844.00, 'indicator', '2025-12-10 10:15:00-08'),
  ('SPX', 6843.00, 'indicator', '2025-12-10 10:30:00-08'),
  ('SPX', 6844.00, 'indicator', '2025-12-10 10:45:00-08'),
  ('SPX', 6845.00, 'indicator', '2025-12-10 11:00:00-08'),
  ('SPX', 6844.00, 'indicator', '2025-12-10 11:15:00-08'),
  ('SPX', 6843.00, 'indicator', '2025-12-10 11:30:00-08'),
  ('SPX', 6842.00, 'indicator', '2025-12-10 11:45:00-08'),
  ('SPX', 6841.00, 'indicator', '2025-12-10 12:00:00-08'),
  ('SPX', 6840.00, 'indicator', '2025-12-10 12:15:00-08'),
  ('SPX', 6839.00, 'indicator', '2025-12-10 12:30:00-08'),
  ('SPX', 6838.00, 'indicator', '2025-12-10 12:45:00-08'),
  ('SPX', 6837.00, 'indicator', '2025-12-10 12:58:00-08');

-- ============================================================================
-- LEVELS (Positioned to trigger qualification)
-- ============================================================================
-- VWAP trending up, below price (bullish bias)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1', 'vwap', 6820.00, 'tradingview', 'VWAP', '2025-12-10 06:30:00-08'),
  ('MES1', 'vwap', 6828.00, 'tradingview', 'VWAP', '2025-12-10 08:00:00-08'),
  ('MES1', 'vwap', 6835.00, 'tradingview', 'VWAP', '2025-12-10 10:00:00-08');

-- POC also below price (bullish bias)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1', 'poc', 6822.00, 'tradingview', 'POC', '2025-12-10 06:30:00-08');

-- Settlement well below (bullish bias)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1', 'settlement', 6810.00, 'tradingview', 'Settlement', '2025-12-10 06:30:00-08');

-- Support levels (will trigger near_support)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1', 'on_low', 6825.00, 'tradingview', 'ON Low', '2025-12-10 06:30:00-08'),
  ('MES1', 'val', 6827.00, 'tradingview', 'VAL', '2025-12-10 06:30:00-08');

-- Resistance levels (will trigger near_resistance / into_resistance)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1', 'on_high', 6846.00, 'tradingview', 'ON High', '2025-12-10 06:30:00-08'),
  ('MES1', 'vah', 6844.00, 'tradingview', 'VAH', '2025-12-10 06:30:00-08'),
  ('MES1', 'prior_rth_high', 6847.00, 'tradingview', 'Prior RTH High', '2025-12-10 06:30:00-08');

-- Create confluence cluster at 6845 (multiple levels within 5 points)
INSERT INTO levels (ticker, name, price, source, display_name, timestamp) VALUES
  ('MES1', 'hod', 6845.50, 'tradingview', 'HOD', '2025-12-10 09:00:00-08'),
  ('MES1', 'ibh', 6846.50, 'tradingview', 'IBH', '2025-12-10 09:00:00-08');

-- ============================================================================
-- FVG ZONES (Demand/Supply zones)
-- ============================================================================
-- Bullish FVG zone at 6828 (aligned with bullish signals)
INSERT INTO zones (ticker, name, top_price, bottom_price, timestamp) VALUES
  ('MES1', 'demand', 6830.00, 6826.00, '2025-12-10 06:30:00-08');

-- Bearish FVG zone at 6844 (aligned with resistance)
INSERT INTO zones (ticker, name, top_price, bottom_price, timestamp) VALUES
  ('MES1', 'supply', 6847.00, 6843.00, '2025-12-10 09:00:00-08');

-- ============================================================================
-- SIGNAL ALERTS (Positioned to trigger qualification tags)
-- ============================================================================

-- Signal 1: Bullish near support (6827) + bias_aligned + in FVG
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 80, 6827.00, 'signal', '2025-12-10 06:45:00-08');

-- Signal 2: Bullish with confluence (near 6833, multiple levels nearby)
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 78, 6833.00, 'signal', '2025-12-10 07:30:00-08');

-- Signal 3: Bullish near resistance (should get into_resistance penalty)
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 75, 6844.00, 'signal', '2025-12-10 09:15:00-08');

-- Signal 4: Bearish at resistance (near_resistance bonus)
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 82, 6845.00, 'signal', '2025-12-10 09:00:00-08');

-- Signal 5: Bearish opposed to bias (price > key levels = bearish opposed)
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bearish signal', 'bearish', 70, 6843.00, 'signal', '2025-12-10 09:30:00-08');

-- Signal 6: Bullish with strong confluence (6845 - multiple levels clustered)
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 85, 6845.00, 'signal', '2025-12-10 10:00:00-08');

-- Signal 7: Low confidence, should be skipped
INSERT INTO alerts (ticker, source, message, direction, confidence, price, alert_type, timestamp) VALUES
  ('SPX', 'tradingview', '1m bullish signal', 'bullish', 60, 6840.00, 'signal', '2025-12-10 10:30:00-08');

-- ============================================================================
-- SUMMARY
-- ============================================================================
-- Expected qualification tags:
--   ✅ bias_aligned:bullish (most bullish signals)
--   ✅ near_support (signal at 6827)
--   ✅ confluence:4+ (signals at 6833, 6845)
--   ✅ into_resistance (bullish at 6844)
--   ✅ near_resistance (bearish at 6845)
--   ✅ bias_opposed:bearish (bearish signals)
--   ✅ in_fvg:bullish (signal at 6827)
--
-- Run: docker exec -i keryx-postgres psql -U keryx -d keryx < apps/postgres/seed_enriched_backtest.sql
-- ============================================================================
