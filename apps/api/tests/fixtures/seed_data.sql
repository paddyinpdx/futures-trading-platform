-- Seed Data for Test Database
-- Generated: 2026-01-12T07:59:59.659962
-- Source: Production database (anonymized)

-- This file is auto-generated. Do not edit manually.
-- To regenerate: python scripts/extract_seed_data.py

-- Set search_path to resolve unqualified table names
SET search_path TO public;

BEGIN;

-- Trade Alerts
INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message, icons) VALUES
  ('6efc264f-ab1a-438f-b409-f5fef17b28d6', '2026-01-09T18:35:01.616034+00:00', 'SPX', 'REV', 'bullish', 6967.98, 'REV|SPX|bullish|Pinbar (95%)|6967.98', '🟢'),
  ('0207b78f-3531-401e-bae4-bd868885d751', '2026-01-09T15:50:01.418252+00:00', 'SPX', 'REV', 'bearish', 6940.84, 'REV|SPX|bearish|Multi-Candle Reversal (100%)|6940.84', '🔴'),
  ('bc8b7d78-37e6-4a8a-b3f4-fc3941e90c80', '2026-01-08T19:25:00.849647+00:00', 'SPX', 'REV', 'bullish', 6915.31, 'REV|SPX|bullish|Pinbar (87%)|6915.31', '🟢');

-- Trade Alert Confidences
INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details, qualification_trace, created_at) VALUES
  ('b587efbe-7add-404f-aea8-19f52cd87f1c', '0207b78f-3531-401e-bae4-bd868885d751', 100, 85, '{"tags": ["conditions:weak:3.0:-15"], "action": "trade", "skip_reason": null, "stop_loss_pct": 30.0, "nearest_support": null, "confluence_count": 1, "directional_bias": null, "profit_target_pct": 50.0, "nearest_resistance": null}', '{"steps": [{"check": "Level Context", "effect": "No effect (1 levels nearby)", "against": "SPX:5m21EMA", "reported_at": "2026-01-09T15:50:01.410069+00:00", "score_after": 100}, {"check": "Support Proximity", "effect": "N/A (no support levels)", "against": null, "reported_at": null, "score_after": 100}, {"check": "Resistance Proximity", "effect": "N/A (no resistance levels)", "against": null, "reported_at": null, "score_after": 100}, {"check": "Volatility Check", "effect": "Pass (92%ile)", "against": "MES1:volatility", "reported_at": null, "score_after": 100}, {"check": "Momentum Check", "effect": "Pass (BearAccel)", "against": "MES1:BearAccel", "reported_at": null, "score_after": 100}, {"check": "Weak Conditions", "effect": "-15 (opinion 3.0)", "against": "MES1:opinion", "reported_at": null, "score_after": 85}, {"check": "Overextension", "effect": "Normal (0.3\u03c3)", "against": "MES1:overextension", "reported_at": null, "score_after": 85}, {"check": "Trend Deceleration", "effect": "N/A (BearAccel)", "against": "MES1:BearAccel", "reported_at": null, "score_after": 85}, {"check": "FVG Zone", "effect": "N/A (no active zones)", "against": null, "reported_at": null, "score_after": 85}, {"check": "Session Time (07:50 PT)", "effect": "Normal session (1.0x)", "against": "time:session", "reported_at": "2026-01-09T07:50:01.418252-08:00", "score_after": 85}], "result": {"action": "trade", "change": "-15", "final_confidence": 85}, "signal": {"direction": "bearish", "original_confidence": 100}}', '2026-01-10T05:34:48.876973+00:00'),
  ('ad7f8381-527f-4997-90da-5e4d45ff3f4d', '6efc264f-ab1a-438f-b409-f5fef17b28d6', 95, 81, '{"tags": ["level_context:+1:1_levels", "conditions:weak:1.2:-15"], "action": "trade", "skip_reason": null, "stop_loss_pct": 30.0, "nearest_support": null, "confluence_count": 1, "directional_bias": null, "profit_target_pct": 50.0, "nearest_resistance": null}', '{"steps": [{"check": "Level Context", "effect": "+1 (1 supportive levels)", "against": "SPX:5m8EMA", "reported_at": "2026-01-09T18:35:01.215308+00:00", "score_after": 96}, {"check": "Support Proximity", "effect": "N/A (no support levels)", "against": null, "reported_at": null, "score_after": 96}, {"check": "Resistance Proximity", "effect": "N/A (no resistance levels)", "against": null, "reported_at": null, "score_after": 96}, {"check": "Volatility Check", "effect": "Pass (47%ile)", "against": "MES1:volatility", "reported_at": null, "score_after": 96}, {"check": "Momentum Check", "effect": "Pass (BullAccel)", "against": "MES1:BullAccel", "reported_at": null, "score_after": 96}, {"check": "Weak Conditions", "effect": "-15 (opinion 1.2)", "against": "MES1:opinion", "reported_at": null, "score_after": 81}, {"check": "Overextension", "effect": "Normal (0.3\u03c3)", "against": "MES1:overextension", "reported_at": null, "score_after": 81}, {"check": "Trend Deceleration", "effect": "N/A (BullAccel)", "against": "MES1:BullAccel", "reported_at": null, "score_after": 81}, {"check": "FVG Zone", "effect": "N/A (no active zones)", "against": null, "reported_at": null, "score_after": 81}, {"check": "Session Time (10:35 PT)", "effect": "Normal session (1.0x)", "against": "time:session", "reported_at": "2026-01-09T10:35:01.616034-08:00", "score_after": 81}], "result": {"action": "trade", "change": "-14", "final_confidence": 81}, "signal": {"direction": "bullish", "original_confidence": 95}}', '2026-01-10T05:34:48.932126+00:00'),
  ('fdf57cb8-c0b0-47a6-b155-f5ffaaab86d8', 'bc8b7d78-37e6-4a8a-b3f4-fc3941e90c80', 87, 100, '{"tags": ["level_price:SPX@6921.38", "level_context:+3:3_levels", "momentum:decel:BearDecel:+10"], "action": "trade", "skip_reason": null, "stop_loss_pct": 30.0, "nearest_support": null, "confluence_count": 3, "directional_bias": null, "profit_target_pct": 50.0, "nearest_resistance": null}', '{"steps": [{"check": "Level Context", "effect": "+3 (3 supportive levels)", "against": "SPX:5m21EMA", "reported_at": "2026-01-08T19:20:04.684001+00:00", "score_after": 90}, {"check": "Support Proximity", "effect": "N/A (no support levels)", "against": null, "reported_at": null, "score_after": 90}, {"check": "Resistance Proximity", "effect": "N/A (no resistance levels)", "against": null, "reported_at": null, "score_after": 90}, {"check": "Volatility Check", "effect": "Pass (58%ile)", "against": "MES1:volatility", "reported_at": null, "score_after": 90}, {"check": "Momentum Check", "effect": "Pass (BearDecel)", "against": "MES1:BearDecel", "reported_at": null, "score_after": 90}, {"check": "Opinion Score", "effect": "Neutral (5.0)", "against": "MES1:opinion", "reported_at": null, "score_after": 90}, {"check": "Overextension", "effect": "Normal (0.4\u03c3)", "against": "MES1:overextension", "reported_at": null, "score_after": 90}, {"check": "Trend Deceleration", "effect": "+10 (BearDecel)", "against": "MES1:BearDecel", "reported_at": null, "score_after": 100}, {"check": "FVG Zone", "effect": "N/A (no active zones)", "against": null, "reported_at": null, "score_after": 100}, {"check": "Session Time (11:25 PT)", "effect": "Normal session (1.0x)", "against": "time:session", "reported_at": "2026-01-08T11:25:00.849647-08:00", "score_after": 100}], "result": {"action": "trade", "change": "+13", "final_confidence": 100}, "signal": {"direction": "bullish", "original_confidence": 87}}', '2026-01-09T01:50:53.581363+00:00');

-- Trades
-- Note: Schema simplified - direction uses long/short, instrument_type/contract_multiplier derived from ticker
-- P&L calculated as: (exit - entry) * multiplier * quantity * direction_sign
-- MES1 multiplier = $5/point
-- Exit settings stored in exit_settings JSONB (stop_loss, take_profit, breakeven)
INSERT INTO trades (id, opened_at, ticker, direction, entry_price, closed_at, exit_price, exit_reason, pnl_pct, pnl_dollars, status, breakeven_triggered, max_drawdown_pct, tags, peak_pnl_pct, entry_order_id, live, price_source, trading_account, config_snapshot, exit_settings, trade_alert_qualification_id, manual, limit_price, ema_reclaimed, ema_reclaim_start, backtest_run_id, approval_required, quantity) VALUES
  -- Trade 1: LONG from 6967.98 to 6972.04 (+4.06 pts) = +$20.30 profit (breakeven exit)
  ('f0bddc53-1614-4f87-8deb-156b0fca5315', '2026-01-09T18:35:01.616034+00:00', 'MES1', 'long', 6967.98, '2026-01-10T05:34:49.052883+00:00', 6972.04, 'breakeven', 0.06, 20.30, 'closed', TRUE, 0.00, 'level_context:+1:1_levels,conditions:weak:1.2:-15', 0.10, NULL, FALSE, 'backtest', 'TestAccount', '{"trailing": {"enabled": false, "trail_pct": 15.0, "trigger_pct": 30.0}, "breakeven": {"enabled": true, "lock_pct": 5.0, "trigger_pct": 35.0}, "stop_loss_pct": 30.0, "max_open_trades": 3, "profit_target_pct": null, "exit_on_loss_of_ema": {"ema": 8, "reclaim_minutes": 10}}', '{"stop_loss": {"static_price": 6937.98}, "breakeven": {"mode": "price_pct"}}', 'ad7f8381-527f-4997-90da-5e4d45ff3f4d', FALSE, NULL, FALSE, NULL, NULL, FALSE, 1),
  -- Trade 2: SHORT from 6940.84 to 6945.74 (+4.90 pts = loss for short) = -$24.50 loss (stop loss exit)
  ('89e06d44-94c3-422c-807b-6299f514e8bd', '2026-01-09T15:50:01.418252+00:00', 'MES1', 'short', 6940.84, '2026-01-10T05:34:48.893590+00:00', 6945.74, 'stop_loss', -0.07, -24.50, 'closed', FALSE, -0.07, 'conditions:weak:3.0:-15', 0.02, NULL, FALSE, 'backtest', 'TestAccount', '{"trailing": {"enabled": false, "trail_pct": 15.0, "trigger_pct": 30.0}, "breakeven": {"enabled": true, "lock_pct": 5.0, "trigger_pct": 35.0}, "stop_loss_pct": 30.0, "max_open_trades": 3, "profit_target_pct": null, "exit_on_loss_of_ema": {"ema": 8, "reclaim_minutes": 10}}', '{"stop_loss": {"static_price": 6945.84}, "breakeven": {"mode": "price_pct"}}', 'b587efbe-7add-404f-aea8-19f52cd87f1c', FALSE, NULL, FALSE, '2026-01-10T05:34:48.881851+00:00', NULL, FALSE, 1),
  -- Trade 3: Pending LONG order (no P&L yet)
  ('e8b643fd-310f-4633-a511-09a50c8169a8', '2026-01-09T01:50:53.582126+00:00', 'MES1', 'long', 6915.31, NULL, NULL, NULL, NULL, NULL, 'pending', FALSE, 0.00, '', 0.00, NULL, FALSE, 'live', 'TestAccount', NULL, '{"stop_loss": {"static_price": 6905.31}, "breakeven": {"mode": "price_level"}}', 'fdf57cb8-c0b0-47a6-b155-f5ffaaab86d8', FALSE, 6915.31, FALSE, NULL, NULL, TRUE, 1);

-- Market Conditions
INSERT INTO market_conditions (id, ticker, created_at, opinion_score, overextension, momentum_state, volatility_percentile, price_deviation, volume_surge, price_structure, time_multiplier, session_progress, source) VALUES
  ('059f053e-1c7b-4227-a1ed-f35f5c270897', 'MES1', '2026-01-12T15:55:02.066135+00:00', 7.00, 1.23, 'BullAccel', 85, 0.63, FALSE, 'TrendingUp', 1.00, 20, 'conditions-0dte'),
  ('01884073-b81a-49cf-97b7-c39d87ce83c6', 'MES1', '2026-01-12T15:50:00.419918+00:00', 10.00, 1.25, 'BearDecel', 85, 0.27, FALSE, 'Ranging', 1.00, 19, 'conditions-0dte'),
  ('6603a788-bdd9-4791-b1a0-fffd7f7ca250', 'MES1', '2026-01-12T15:45:02.676072+00:00', 10.00, 1.30, 'BearDecel', 86, 0.16, FALSE, 'TrendingDn', 1.00, 17, 'conditions-0dte');

-- Levels
INSERT INTO levels (id, ticker, name, display_name, price, source, tv_alert_message, created_at) VALUES
  (119395, 'MES1', 'rvw_dalt', 'Daily Alt VWAP', 6982.77, 'RVW', 'RVW|MES1!|DAlt|6982.7675802286', '2026-01-12T15:55:02.215751+00:00'),
  (119394, 'SPX', '1m200SMA', '1m 200 SMA', 6967.13, 'MA', 'MA|SPX|1m200SMA|6967.1313000002', '2026-01-12T15:55:02.214160+00:00'),
  (119393, 'MES1', '5m21EMA', '5m 21 EMA', 6989.81, 'MA', 'MA|MES1!|5m21EMA|6989.8064856376', '2026-01-12T15:55:02.209964+00:00'),
  (119392, 'MES1', 'D50EMA', 'Daily 50 EMA', 6888.44, 'MA', 'MA|MES1!|D50EMA|6888.4366835412', '2026-01-12T15:55:02.204539+00:00'),
  (119391, 'MES1', 'rvw_q', 'Quarterly VWAP', 6955.85, 'RVW', 'RVW|MES1!|Q|6955.8490834377', '2026-01-12T15:55:02.203322+00:00'),
  (119390, 'MNQ1', 'D200EMA', 'Daily 200 EMA', 24186.10, 'MA', 'MA|MNQ1!|D200EMA|24186.0952175833', '2026-01-12T15:55:02.202957+00:00'),
  (119389, 'MES1', 'D200EMA', 'Daily 200 EMA', 6581.40, 'MA', 'MA|MES1!|D200EMA|6581.4029820114', '2026-01-12T15:55:02.198847+00:00'),
  (119388, 'SPX', 'D50EMA', 'Daily 50 EMA', 6822.20, 'MA', 'MA|SPX|D50EMA|6822.2013167412', '2026-01-12T15:55:02.197831+00:00'),
  (119387, 'SPX', '5m8EMA', '5m 8 EMA', 6959.06, 'MA', 'MA|SPX|5m8EMA|6959.0557907769', '2026-01-12T15:55:02.197698+00:00'),
  (119386, 'MES1', 'rvw_w', 'Weekly VWAP', 6982.77, 'RVW', 'RVW|MES1!|W|6982.7675802286', '2026-01-12T15:55:02.192480+00:00');

-- Zones
INSERT INTO zones (id, ticker, name, top_price, bottom_price, tv_alert_message, invalidated_at, created_at) VALUES
  (443, 'MES1', 'demand', 6979.25, 6970.00, 'FVGACTIVE|MES1!|bull|6633.75|6629.25;bull|6855|6849.25;bull|6878.5|6874;bull|6882.5|6879.25;bull|6889.25|6885.5;bull|6979.25|6970', NULL, '2026-01-12T14:45:02.747093+00:00'),
  (442, 'MES1', 'demand', 7007.00, 7003.75, 'FVGACTIVE|MES1!|bull|6633.75|6629.25;bull|6855|6849.25;bull|6878.5|6874;bull|6882.5|6879.25;bull|6889.25|6885.5;bull|6989.75|6984.5;bull|7007|7003.75', '2026-01-09T20:59:47.425406+00:00', '2026-01-09T18:40:00.495516+00:00'),
  (441, 'MES1', 'demand', 7001.50, 6997.25, 'FVGACTIVE|MES1!|bull|6633.75|6629.25;bull|6855|6849.25;bull|6878.5|6874;bull|6882.5|6879.25;bull|6889.25|6885.5;bull|6989.75|6984.5;bull|7001.5|6997.25', '2026-01-09T18:09:38.392506+00:00', '2026-01-09T16:55:00.595174+00:00'),
  (440, 'MES1', 'demand', 6989.75, 6984.50, 'FVGACTIVE|MES1!|bull|6633.75|6629.25;bull|6855|6849.25;bull|6878.5|6874;bull|6882.5|6879.25;bull|6889.25|6885.5;bull|6989.75|6984.5', '2026-01-12T14:30:00.821428+00:00', '2026-01-09T16:10:00.605904+00:00'),
  (439, 'MES1', 'supply', 6992.25, 6985.75, 'FVGACTIVE|MES1!|bull|6633.75|6629.25;bull|6855|6849.25;bull|6878.5|6874;bull|6882.5|6879.25;bull|6889.25|6885.5;bear|6992.25|6985.75', '2026-01-09T16:02:26.429817+00:00', '2026-01-09T15:50:00.512359+00:00');


-- Synthetic SPX zones for testing (production only has MES1 zones)
INSERT INTO zones (ticker, name, top_price, bottom_price, tv_alert_message, created_at) VALUES
  ('SPX', 'demand', 6950.00, 6945.00, 'SYNTHETIC|SPX|demand zone for testing', NOW() - INTERVAL '1 hour'),
  ('SPX', 'supply', 7000.00, 6995.00, 'SYNTHETIC|SPX|supply zone for testing', NOW() - INTERVAL '2 hours'),
  ('SPX', 'demand', 6900.00, 6895.00, 'SYNTHETIC|SPX|demand zone for testing', NOW() - INTERVAL '3 hours');
-- Gaps
INSERT INTO gaps (id, ticker, distance, direction, fill_price, tv_alert_message, filled_at, created_at) VALUES
  ('549f6833-6dfb-4825-8ba9-2dc4f18df0a4', 'SPX', 18.02, 'down', 6921.61, 'CAG|SPX|prior_close:6929.62|gap:18.02|gapfill:6921.61|gapdir:down', NULL, '2025-12-29T18:41:01.670394+00:00'),
  ('94d6f06a-425d-4c67-a8ba-606eaafdd0e3', 'SPX', 18.02, 'down', 6921.61, 'CAG|SPX|prior_close:6929.62|gap:18.02|gapfill:6921.61|gapdir:down', '2025-12-29T18:41:01.660068+00:00', '2025-12-29T18:40:02.633901+00:00'),
  ('1aa157f6-967d-4f45-bb66-f0b08d5ed4bc', 'SPX', 18.02, 'down', 6921.61, 'CAG|SPX|close:6929.62|gap:18.02|gapfill:6921.61|gapdir:down', '2025-12-29T18:40:02.628538+00:00', '2025-12-29T17:51:00.902702+00:00');

-- Level Alerts
INSERT INTO level_alerts (id, created_at, ticker, source, level_name, level_price, current_price, distance, proximity_type, tv_alert_message, icons) VALUES
  ('fd7a5825-6612-4b79-a814-59b233f2e5f2', '2026-01-12T15:55:02.096638+00:00', 'MES1', 'KDL', 'settlement', 0.00, 0.00, 0.00, 'near', 'MES1! approaching Settlement', '📍📏'),
  ('ec7ef4c8-c2e0-4e84-8602-3560a1a8a25e', '2026-01-12T15:26:01.445308+00:00', 'MNQ1', 'KDL', 'settlement', 0.00, 0.00, 0.00, 'near', 'MNQ1! approaching Settlement', '📍📏'),
  ('23e804ce-6dbb-40aa-ad38-1dbc7d14e913', '2026-01-12T15:24:30.501102+00:00', 'MNQ1', 'KDL', 'settlement', 0.00, 0.00, 0.00, 'near', 'MNQ1! approaching Settlement', '📍📏');


-- ============================================================================
-- BACKTEST TEST DATA
-- All backtest tests should use 2025-01-15 as the standard test date
-- ============================================================================

-- SPX Prices for backtest tests (backtester uses SPX as "family leader" for price lookups)
-- 2025-01-15: 14:30 UTC = 6:30 AM PT (market open) through 21:00 UTC = 1:00 PM PT (0DTE close)
INSERT INTO prices (ticker, price, source, created_at) VALUES
  ('SPX', 6000.00, 'SCHWAB', '2025-01-15 14:30:00+00'),
  ('SPX', 6005.00, 'SCHWAB', '2025-01-15 14:35:00+00'),
  ('SPX', 6010.00, 'SCHWAB', '2025-01-15 14:40:00+00'),
  ('SPX', 6015.00, 'SCHWAB', '2025-01-15 14:45:00+00'),
  ('SPX', 6012.00, 'SCHWAB', '2025-01-15 14:50:00+00'),
  ('SPX', 6008.00, 'SCHWAB', '2025-01-15 14:55:00+00'),
  ('SPX', 6010.00, 'SCHWAB', '2025-01-15 15:00:00+00'),
  ('SPX', 6012.00, 'SCHWAB', '2025-01-15 15:05:00+00'),
  ('SPX', 6015.00, 'SCHWAB', '2025-01-15 15:10:00+00'),
  ('SPX', 6018.00, 'SCHWAB', '2025-01-15 15:15:00+00'),
  ('SPX', 6020.00, 'SCHWAB', '2025-01-15 15:20:00+00'),
  ('SPX', 6022.00, 'SCHWAB', '2025-01-15 15:25:00+00'),
  ('SPX', 6025.00, 'SCHWAB', '2025-01-15 15:30:00+00'),
  ('SPX', 6023.00, 'SCHWAB', '2025-01-15 15:35:00+00'),
  ('SPX', 6020.00, 'SCHWAB', '2025-01-15 15:40:00+00'),
  ('SPX', 6018.00, 'SCHWAB', '2025-01-15 15:45:00+00'),
  ('SPX', 6015.00, 'SCHWAB', '2025-01-15 15:50:00+00'),
  ('SPX', 6012.00, 'SCHWAB', '2025-01-15 15:55:00+00'),
  ('SPX', 6010.00, 'SCHWAB', '2025-01-15 16:00:00+00'),
  ('SPX', 6008.00, 'SCHWAB', '2025-01-15 16:05:00+00'),
  ('SPX', 6005.00, 'SCHWAB', '2025-01-15 16:10:00+00'),
  ('SPX', 6003.00, 'SCHWAB', '2025-01-15 16:15:00+00'),
  ('SPX', 6000.00, 'SCHWAB', '2025-01-15 16:20:00+00'),
  ('SPX', 5998.00, 'SCHWAB', '2025-01-15 16:25:00+00'),
  ('SPX', 5995.00, 'SCHWAB', '2025-01-15 16:30:00+00'),
  ('SPX', 5998.00, 'SCHWAB', '2025-01-15 16:35:00+00'),
  ('SPX', 6000.00, 'SCHWAB', '2025-01-15 16:40:00+00'),
  ('SPX', 6005.00, 'SCHWAB', '2025-01-15 16:45:00+00'),
  ('SPX', 6010.00, 'SCHWAB', '2025-01-15 16:50:00+00'),
  ('SPX', 6015.00, 'SCHWAB', '2025-01-15 16:55:00+00'),
  ('SPX', 6020.00, 'SCHWAB', '2025-01-15 17:00:00+00'),
  ('SPX', 6025.00, 'SCHWAB', '2025-01-15 17:05:00+00'),
  ('SPX', 6030.00, 'SCHWAB', '2025-01-15 17:10:00+00'),
  ('SPX', 6035.00, 'SCHWAB', '2025-01-15 17:15:00+00'),
  ('SPX', 6040.00, 'SCHWAB', '2025-01-15 17:20:00+00'),
  ('SPX', 6045.00, 'SCHWAB', '2025-01-15 17:25:00+00'),
  ('SPX', 6050.00, 'SCHWAB', '2025-01-15 17:30:00+00'),
  ('SPX', 6052.00, 'SCHWAB', '2025-01-15 17:35:00+00'),
  ('SPX', 6055.00, 'SCHWAB', '2025-01-15 17:40:00+00'),
  ('SPX', 6058.00, 'SCHWAB', '2025-01-15 17:45:00+00'),
  ('SPX', 6060.00, 'SCHWAB', '2025-01-15 17:50:00+00'),
  ('SPX', 6062.00, 'SCHWAB', '2025-01-15 17:55:00+00'),
  ('SPX', 6065.00, 'SCHWAB', '2025-01-15 18:00:00+00'),
  ('SPX', 6068.00, 'SCHWAB', '2025-01-15 18:05:00+00'),
  ('SPX', 6070.00, 'SCHWAB', '2025-01-15 18:10:00+00'),
  ('SPX', 6072.00, 'SCHWAB', '2025-01-15 18:15:00+00'),
  ('SPX', 6075.00, 'SCHWAB', '2025-01-15 18:20:00+00'),
  ('SPX', 6078.00, 'SCHWAB', '2025-01-15 18:25:00+00'),
  ('SPX', 6080.00, 'SCHWAB', '2025-01-15 18:30:00+00'),
  ('SPX', 6082.00, 'SCHWAB', '2025-01-15 18:35:00+00'),
  ('SPX', 6085.00, 'SCHWAB', '2025-01-15 18:40:00+00'),
  ('SPX', 6087.00, 'SCHWAB', '2025-01-15 18:45:00+00'),
  ('SPX', 6090.00, 'SCHWAB', '2025-01-15 18:50:00+00'),
  ('SPX', 6092.00, 'SCHWAB', '2025-01-15 18:55:00+00'),
  ('SPX', 6095.00, 'SCHWAB', '2025-01-15 19:00:00+00'),
  ('SPX', 6097.00, 'SCHWAB', '2025-01-15 19:05:00+00'),
  ('SPX', 6100.00, 'SCHWAB', '2025-01-15 19:10:00+00'),
  ('SPX', 6102.00, 'SCHWAB', '2025-01-15 19:15:00+00'),
  ('SPX', 6105.00, 'SCHWAB', '2025-01-15 19:20:00+00'),
  ('SPX', 6107.00, 'SCHWAB', '2025-01-15 19:25:00+00'),
  ('SPX', 6110.00, 'SCHWAB', '2025-01-15 19:30:00+00'),
  ('SPX', 6112.00, 'SCHWAB', '2025-01-15 19:35:00+00'),
  ('SPX', 6115.00, 'SCHWAB', '2025-01-15 19:40:00+00'),
  ('SPX', 6117.00, 'SCHWAB', '2025-01-15 19:45:00+00'),
  ('SPX', 6120.00, 'SCHWAB', '2025-01-15 19:50:00+00'),
  ('SPX', 6122.00, 'SCHWAB', '2025-01-15 19:55:00+00'),
  ('SPX', 6125.00, 'SCHWAB', '2025-01-15 20:00:00+00'),
  ('SPX', 6127.00, 'SCHWAB', '2025-01-15 20:05:00+00'),
  ('SPX', 6130.00, 'SCHWAB', '2025-01-15 20:10:00+00'),
  ('SPX', 6132.00, 'SCHWAB', '2025-01-15 20:15:00+00'),
  ('SPX', 6135.00, 'SCHWAB', '2025-01-15 20:20:00+00'),
  ('SPX', 6137.00, 'SCHWAB', '2025-01-15 20:25:00+00'),
  ('SPX', 6140.00, 'SCHWAB', '2025-01-15 20:30:00+00'),
  ('SPX', 6142.00, 'SCHWAB', '2025-01-15 20:35:00+00'),
  ('SPX', 6145.00, 'SCHWAB', '2025-01-15 20:40:00+00'),
  ('SPX', 6147.00, 'SCHWAB', '2025-01-15 20:45:00+00'),
  ('SPX', 6150.00, 'SCHWAB', '2025-01-15 20:50:00+00'),
  ('SPX', 6152.00, 'SCHWAB', '2025-01-15 20:55:00+00'),
  ('SPX', 6155.00, 'SCHWAB', '2025-01-15 21:00:00+00');

-- MES1 Trade Alerts for backtest tests (2025-01-15)
-- These alerts will be processed during backtests with same-ticker profiles
INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message, icons) VALUES
  -- Bullish alert at 14:40 UTC (6:40 AM PT) - during morning rally
  ('a1b2c3d4-1111-4444-aaaa-111111111111', '2025-01-15 14:40:00+00', 'MES1', 'REV', 'bullish', 6010.00, 'REV|MES1|bullish|Test Pinbar (80%)|6010.00', '🟢'),
  -- Bearish alert at 15:45 UTC (7:45 AM PT) - during pullback
  ('a1b2c3d4-2222-4444-aaaa-222222222222', '2025-01-15 15:45:00+00', 'MES1', 'REV', 'bearish', 6018.00, 'REV|MES1|bearish|Test Engulfing (75%)|6018.00', '🔴'),
  -- Bullish alert at 16:35 UTC (8:35 AM PT) - at support
  ('a1b2c3d4-3333-4444-aaaa-333333333333', '2025-01-15 16:35:00+00', 'MES1', 'REV', 'bullish', 5998.00, 'REV|MES1|bullish|Test Hammer (85%)|5998.00', '🟢');

-- SPX Trade Alerts for cross-ticker backtest tests (2025-01-15)
-- These alerts are used when profile has position_ticker=MES1 but trade_alert_ticker=SPX
-- The SPX price in the alert (5982.00) should NOT be used as entry price for MES1 trades
-- Instead, the MES1 price from TimeContext (6001.75 at 14:40) should be used
INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message, icons) VALUES
  -- SPX bullish alert at 14:40 UTC - same time as MES1 price 6001.75
  -- Alert price is 5982 (SPX), but MES1 entry should use 6001.75 (from prices table)
  ('c1c2c3c4-1111-5555-cccc-111111111111', '2025-01-15 14:40:00+00', 'SPX', 'REV', 'bullish', 5982.00, 'REV|SPX|bullish|Cross-Ticker Test (80%)|5982.00', '🟢');

-- Trade Alert Qualifications for backtest test alerts
INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details, created_at) VALUES
  ('b1b2c3d4-1111-4444-bbbb-111111111111', 'a1b2c3d4-1111-4444-aaaa-111111111111', 80, 80, '{"tags": [], "action": "trade", "skip_reason": null}', '2025-01-15 14:40:00+00'),
  ('b1b2c3d4-2222-4444-bbbb-222222222222', 'a1b2c3d4-2222-4444-aaaa-222222222222', 75, 75, '{"tags": [], "action": "trade", "skip_reason": null}', '2025-01-15 15:45:00+00'),
  ('b1b2c3d4-3333-4444-bbbb-333333333333', 'a1b2c3d4-3333-4444-aaaa-333333333333', 85, 85, '{"tags": [], "action": "trade", "skip_reason": null}', '2025-01-15 16:35:00+00'),
  -- Cross-ticker SPX alert qualification (for test_cross_ticker_uses_position_ticker_price)
  ('d1d2d3d4-1111-5555-dddd-111111111111', 'c1c2c3c4-1111-5555-cccc-111111111111', 80, 80, '{"tags": [], "action": "trade", "skip_reason": null}', '2025-01-15 14:40:00+00');

-- Levels for backtest test date (2025-01-15)
INSERT INTO levels (ticker, name, display_name, price, source, tv_alert_message, created_at) VALUES
  ('SPX', '5m8EMA', '5m 8 EMA', 6008.00, 'MA', 'MA|SPX|5m8EMA|6008.00', '2025-01-15 14:30:00+00'),
  ('SPX', '5m21EMA', '5m 21 EMA', 6005.00, 'MA', 'MA|SPX|5m21EMA|6005.00', '2025-01-15 14:30:00+00'),
  ('SPX', 'D50EMA', 'Daily 50 EMA', 5950.00, 'MA', 'MA|SPX|D50EMA|5950.00', '2025-01-15 14:30:00+00');

-- MES1 Prices for backtest tests (2025-01-15 and 2025-01-16)
-- Price data extracted from production and backdated for test fixtures
INSERT INTO prices (ticker, price, source, created_at) VALUES
  -- 2025-01-15 market hours (UTC times cover 14:30-21:00 = 9:30am-4pm ET)
  ('MES1', 5998.25, 'SCHWAB', '2025-01-15 14:30:00+00'),
  ('MES1', 6001.25, 'SCHWAB', '2025-01-15 14:35:00+00'),
  ('MES1', 6001.75, 'SCHWAB', '2025-01-15 14:40:00+00'),
  ('MES1', 6000.50, 'SCHWAB', '2025-01-15 14:45:00+00'),
  ('MES1', 6003.50, 'SCHWAB', '2025-01-15 14:50:00+00'),
  ('MES1', 6007.00, 'SCHWAB', '2025-01-15 14:55:00+00'),
  ('MES1', 6008.50, 'SCHWAB', '2025-01-15 15:00:00+00'),
  ('MES1', 6006.25, 'SCHWAB', '2025-01-15 15:05:00+00'),
  ('MES1', 6005.75, 'SCHWAB', '2025-01-15 15:10:00+00'),
  ('MES1', 6005.50, 'SCHWAB', '2025-01-15 15:15:00+00'),
  ('MES1', 6005.25, 'SCHWAB', '2025-01-15 15:20:00+00'),
  ('MES1', 6002.75, 'SCHWAB', '2025-01-15 15:25:00+00'),
  ('MES1', 5998.50, 'SCHWAB', '2025-01-15 15:30:00+00'),
  ('MES1', 5999.75, 'SCHWAB', '2025-01-15 15:35:00+00'),
  ('MES1', 6002.50, 'SCHWAB', '2025-01-15 15:40:00+00'),
  ('MES1', 6002.50, 'SCHWAB', '2025-01-15 15:45:00+00'),
  ('MES1', 6003.00, 'SCHWAB', '2025-01-15 15:50:00+00'),
  ('MES1', 6006.75, 'SCHWAB', '2025-01-15 15:55:00+00'),
  ('MES1', 6001.75, 'SCHWAB', '2025-01-15 16:00:00+00'),
  ('MES1', 6009.50, 'SCHWAB', '2025-01-15 16:05:00+00'),
  ('MES1', 6009.00, 'SCHWAB', '2025-01-15 16:10:00+00'),
  ('MES1', 6001.00, 'SCHWAB', '2025-01-15 16:15:00+00'),
  ('MES1', 5995.00, 'SCHWAB', '2025-01-15 16:20:00+00'),
  ('MES1', 5996.50, 'SCHWAB', '2025-01-15 16:25:00+00'),
  ('MES1', 6006.50, 'SCHWAB', '2025-01-15 16:30:00+00'),
  ('MES1', 6011.00, 'SCHWAB', '2025-01-15 16:35:00+00'),
  ('MES1', 6009.00, 'SCHWAB', '2025-01-15 16:40:00+00'),
  ('MES1', 6007.75, 'SCHWAB', '2025-01-15 16:45:00+00'),
  ('MES1', 6011.50, 'SCHWAB', '2025-01-15 16:50:00+00'),
  ('MES1', 6012.00, 'SCHWAB', '2025-01-15 16:55:00+00'),
  ('MES1', 6011.00, 'SCHWAB', '2025-01-15 17:00:00+00'),
  ('MES1', 6008.50, 'SCHWAB', '2025-01-15 17:05:00+00'),
  ('MES1', 6011.75, 'SCHWAB', '2025-01-15 17:10:00+00'),
  ('MES1', 6012.50, 'SCHWAB', '2025-01-15 17:15:00+00'),
  ('MES1', 6014.00, 'SCHWAB', '2025-01-15 17:20:00+00'),
  ('MES1', 6013.00, 'SCHWAB', '2025-01-15 17:25:00+00'),
  ('MES1', 6012.75, 'SCHWAB', '2025-01-15 17:30:00+00'),
  ('MES1', 6016.75, 'SCHWAB', '2025-01-15 17:35:00+00'),
  ('MES1', 6015.50, 'SCHWAB', '2025-01-15 17:40:00+00'),
  ('MES1', 6013.25, 'SCHWAB', '2025-01-15 17:45:00+00'),
  ('MES1', 6013.00, 'SCHWAB', '2025-01-15 17:50:00+00'),
  ('MES1', 6011.25, 'SCHWAB', '2025-01-15 17:55:00+00'),
  ('MES1', 6007.50, 'SCHWAB', '2025-01-15 18:00:00+00'),
  ('MES1', 6006.50, 'SCHWAB', '2025-01-15 18:05:00+00'),
  ('MES1', 6007.50, 'SCHWAB', '2025-01-15 18:10:00+00'),
  ('MES1', 6009.50, 'SCHWAB', '2025-01-15 18:15:00+00'),
  ('MES1', 6008.50, 'SCHWAB', '2025-01-15 18:20:00+00'),
  ('MES1', 6006.75, 'SCHWAB', '2025-01-15 18:25:00+00'),
  ('MES1', 6002.50, 'SCHWAB', '2025-01-15 18:30:00+00'),
  ('MES1', 6008.25, 'SCHWAB', '2025-01-15 18:35:00+00'),
  ('MES1', 6010.00, 'SCHWAB', '2025-01-15 18:40:00+00'),
  ('MES1', 6008.25, 'SCHWAB', '2025-01-15 18:45:00+00'),
  ('MES1', 6008.25, 'SCHWAB', '2025-01-15 18:50:00+00'),
  ('MES1', 6010.00, 'SCHWAB', '2025-01-15 18:55:00+00'),
  ('MES1', 6011.75, 'SCHWAB', '2025-01-15 19:00:00+00'),
  ('MES1', 6013.75, 'SCHWAB', '2025-01-15 19:05:00+00'),
  ('MES1', 6011.75, 'SCHWAB', '2025-01-15 19:10:00+00'),
  ('MES1', 6013.25, 'SCHWAB', '2025-01-15 19:15:00+00'),
  ('MES1', 6011.00, 'SCHWAB', '2025-01-15 19:20:00+00'),
  ('MES1', 6009.75, 'SCHWAB', '2025-01-15 19:25:00+00'),
  ('MES1', 6008.25, 'SCHWAB', '2025-01-15 19:30:00+00'),
  ('MES1', 6004.50, 'SCHWAB', '2025-01-15 19:35:00+00'),
  ('MES1', 6007.25, 'SCHWAB', '2025-01-15 19:40:00+00'),
  ('MES1', 6006.00, 'SCHWAB', '2025-01-15 19:45:00+00'),
  ('MES1', 6005.00, 'SCHWAB', '2025-01-15 19:50:00+00'),
  ('MES1', 6004.00, 'SCHWAB', '2025-01-15 19:55:00+00'),
  ('MES1', 5997.50, 'SCHWAB', '2025-01-15 20:00:00+00'),
  ('MES1', 5994.50, 'SCHWAB', '2025-01-15 20:05:00+00'),
  ('MES1', 5996.50, 'SCHWAB', '2025-01-15 20:10:00+00'),
  ('MES1', 5996.00, 'SCHWAB', '2025-01-15 20:15:00+00'),
  ('MES1', 5993.75, 'SCHWAB', '2025-01-15 20:20:00+00'),
  ('MES1', 5987.75, 'SCHWAB', '2025-01-15 20:25:00+00'),
  ('MES1', 5989.50, 'SCHWAB', '2025-01-15 20:30:00+00'),
  ('MES1', 5987.00, 'SCHWAB', '2025-01-15 20:35:00+00'),
  ('MES1', 5986.25, 'SCHWAB', '2025-01-15 20:40:00+00'),
  ('MES1', 5981.00, 'SCHWAB', '2025-01-15 20:45:00+00'),
  ('MES1', 5984.75, 'SCHWAB', '2025-01-15 20:50:00+00'),
  ('MES1', 5984.75, 'SCHWAB', '2025-01-15 20:55:00+00'),
  ('MES1', 5984.50, 'SCHWAB', '2025-01-15 21:00:00+00'),
  -- 2025-01-16 market hours
  ('MES1', 5900.00, 'SCHWAB', '2025-01-16 14:30:00+00'),
  ('MES1', 5905.00, 'SCHWAB', '2025-01-16 14:35:00+00'),
  ('MES1', 5910.00, 'SCHWAB', '2025-01-16 14:40:00+00'),
  ('MES1', 5915.00, 'SCHWAB', '2025-01-16 14:45:00+00'),
  ('MES1', 5920.00, 'SCHWAB', '2025-01-16 14:50:00+00'),
  ('MES1', 5925.00, 'SCHWAB', '2025-01-16 14:55:00+00'),
  ('MES1', 5930.00, 'SCHWAB', '2025-01-16 15:00:00+00'),
  ('MES1', 5935.00, 'SCHWAB', '2025-01-16 15:05:00+00'),
  ('MES1', 5940.00, 'SCHWAB', '2025-01-16 15:10:00+00'),
  ('MES1', 5945.00, 'SCHWAB', '2025-01-16 15:15:00+00'),
  ('MES1', 5950.00, 'SCHWAB', '2025-01-16 15:20:00+00'),
  ('MES1', 5955.00, 'SCHWAB', '2025-01-16 15:25:00+00'),
  ('MES1', 5960.00, 'SCHWAB', '2025-01-16 15:30:00+00'),
  ('MES1', 5965.00, 'SCHWAB', '2025-01-16 15:35:00+00'),
  ('MES1', 5970.00, 'SCHWAB', '2025-01-16 15:40:00+00'),
  ('MES1', 5975.00, 'SCHWAB', '2025-01-16 15:45:00+00'),
  ('MES1', 5980.00, 'SCHWAB', '2025-01-16 15:50:00+00'),
  ('MES1', 5985.00, 'SCHWAB', '2025-01-16 15:55:00+00'),
  ('MES1', 5990.00, 'SCHWAB', '2025-01-16 16:00:00+00'),
  ('MES1', 5995.00, 'SCHWAB', '2025-01-16 16:05:00+00'),
  ('MES1', 6000.00, 'SCHWAB', '2025-01-16 16:10:00+00'),
  ('MES1', 6005.00, 'SCHWAB', '2025-01-16 16:15:00+00'),
  ('MES1', 6010.00, 'SCHWAB', '2025-01-16 16:20:00+00'),
  ('MES1', 6015.00, 'SCHWAB', '2025-01-16 16:25:00+00'),
  ('MES1', 6020.00, 'SCHWAB', '2025-01-16 16:30:00+00'),
  ('MES1', 6025.00, 'SCHWAB', '2025-01-16 16:35:00+00'),
  ('MES1', 6030.00, 'SCHWAB', '2025-01-16 16:40:00+00'),
  ('MES1', 6035.00, 'SCHWAB', '2025-01-16 16:45:00+00'),
  ('MES1', 6040.00, 'SCHWAB', '2025-01-16 16:50:00+00'),
  ('MES1', 6045.00, 'SCHWAB', '2025-01-16 16:55:00+00'),
  ('MES1', 6050.00, 'SCHWAB', '2025-01-16 17:00:00+00'),
  ('MES1', 6055.00, 'SCHWAB', '2025-01-16 17:05:00+00'),
  ('MES1', 6060.00, 'SCHWAB', '2025-01-16 17:10:00+00'),
  ('MES1', 6065.00, 'SCHWAB', '2025-01-16 17:15:00+00'),
  ('MES1', 6070.00, 'SCHWAB', '2025-01-16 17:20:00+00'),
  ('MES1', 6075.00, 'SCHWAB', '2025-01-16 17:25:00+00'),
  ('MES1', 6080.00, 'SCHWAB', '2025-01-16 17:30:00+00'),
  ('MES1', 6085.00, 'SCHWAB', '2025-01-16 17:35:00+00'),
  ('MES1', 6090.00, 'SCHWAB', '2025-01-16 17:40:00+00'),
  ('MES1', 6095.00, 'SCHWAB', '2025-01-16 17:45:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 17:50:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 17:55:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:00:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:05:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:10:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:15:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:20:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:25:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:30:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:35:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:40:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:45:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:50:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 18:55:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:00:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:05:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:10:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:15:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:20:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:25:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:30:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:35:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:40:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:45:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:50:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 19:55:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:00:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:05:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:10:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:15:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:20:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:25:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:30:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:35:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:40:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:45:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:50:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 20:55:00+00'),
  ('MES1', 6100.00, 'SCHWAB', '2025-01-16 21:00:00+00');

-- Dynamic date adjustments for time-sensitive tests
-- Updates closed trades to appear as closed TODAY
UPDATE trades SET closed_at = NOW() - INTERVAL '1 hour'
WHERE status = 'closed' AND closed_at IS NOT NULL;
UPDATE market_conditions SET created_at = NOW() - INTERVAL '30 minutes'
WHERE created_at < NOW() - INTERVAL '1 day';

-- Trading Profiles
INSERT INTO trading_profiles (name, settings, is_active, is_system, description) VALUES
  ('DEFAULT', '{
    "position": {"ticker": "MES1", "quantity": 10},
    "qualification": {"min_confidence": 65, "alert_types": {"reversals": {"enabled": true}, "death_cross": {"enabled": true}, "golden_cross": {"enabled": true}, "orb": {"enabled": false}}},
    "management": {
      "max_open_trades": 3,
      "exit_settings": {
        "stop_loss": {"points_from_entry": -10},
        "take_profit": {"points_from_entry": 20},
        "breakeven": {"enabled": true, "trigger_type": "points", "trigger_value": 10}
      }
    }
  }'::jsonb, true, true, 'System default profile'),
  ('BACKTEST', '{
    "position": {"ticker": "MES1", "quantity": 10},
    "qualification": {"min_confidence": 65, "alert_types": {"reversals": {"enabled": true}, "death_cross": {"enabled": true}, "golden_cross": {"enabled": true}, "orb": {"enabled": false}}},
    "management": {
      "max_open_trades": 3,
      "exit_settings": {
        "stop_loss": {"points_from_entry": -10},
        "take_profit": {"points_from_entry": 20},
        "breakeven": {"enabled": true, "trigger_type": "points", "trigger_value": 10}
      }
    }
  }'::jsonb, false, false, 'Dedicated profile for backtesting experiments')
ON CONFLICT (name) DO NOTHING;

COMMIT;
