-- Seed Data for Test Database
-- Generated: 2026-01-28T11:34:37.636816
-- Source: Production database (anonymized)

-- This file is auto-generated. Do not edit manually.
-- To regenerate: python scripts/extract_seed_data.py

-- Set search_path to resolve unqualified table names
SET search_path TO public;

BEGIN;

-- Trading Profiles (required for API startup)
INSERT INTO trading_profiles (name, settings, is_active, is_system, description) VALUES
  ('DEFAULT', '{"position":{"ticker":"MES1","quantity":10},"management":{"restrictions":[],"exit_settings":{"ema_exit":{"period":8,"enabled":true,"timeframe":"5m","reclaim_minutes":10,"loss_buffer_points":3.0},"trailing":null,"breakeven":{"enabled":true,"trigger_type":"points","trigger_value":10.0},"stop_loss":{"zone_type":null,"level_name":null,"trigger_on":"tick","zone_above":0.0,"zone_below":0.0,"level_offset":null,"static_price":null,"watch_ticker":"SPX","condition_name":null,"pct_from_entry":null,"condition_value":null,"points_from_entry":-10.0,"zone_entry_points":null,"invalidate_zone_above":null,"invalidate_zone_below":null},"take_profit":{"zone_type":null,"level_name":null,"trigger_on":"tick","zone_above":0.0,"zone_below":0.0,"level_offset":null,"static_price":null,"watch_ticker":"SPX","condition_name":null,"pct_from_entry":null,"condition_value":null,"points_from_entry":20.0,"zone_entry_points":null,"invalidate_zone_above":null,"invalidate_zone_below":null}},"eod_risk_close":{"enabled":true,"min_itm_points":5.0,"minutes_before_close":15},"max_open_trades":5},"qualification":{"fvg":{"in_zone_bonus":10},"conditions":{"opinion_boost":{"weak":-15,"prime":20,"developing":10},"deceleration_boost":10,"block_freight_train":true,"overextension_boost":{"high":10,"extreme":15},"min_volatility_percentile":25},"alert_types":{"orb":{"enabled":true,"trade_alert_ticker":"SPX"},"reversals":{"enabled":true,"trade_alert_ticker":"SPX"},"death_cross":{"enabled":true,"trade_alert_ticker":"SPX"},"golden_cross":{"enabled":true,"trade_alert_ticker":"SPX"}},"level_context":{"weights":{"poc":6,"vah":4,"val":4,"vwap":6,"D8EMA":4,"rvw_d":4,"rvw_w":4,"rvw_y":4,"vpoc1":6,"vpoc2":6,"vpoc3":6,"vpoc4":6,"D21EMA":4,"D50EMA":4,"dvw_2d":6,"D200EMA":4,"top_sp1":8,"top_sp2":8,"top_sp3":8,"bottom_sp1":8,"bottom_sp2":8,"bottom_sp3":8,"settlement":8,"on_halfback":6,"prior_rth_low":10,"prior_halfback":6,"prior_rth_high":10},"max_bonus":25,"threshold":5.0,"max_penalty":-25,"resistance_penalty":0.5},"hard_rejections":{"bearish_at_support_distance":2.0,"bullish_at_resistance_distance":2.0},"min_qualified_trade_alert_score":49}}', TRUE, TRUE, 'Test profile'),
  ('BACKTEST', '{"position":{"ticker":"MES1","quantity":10},"management":{"restrictions":[],"exit_settings":{"ema_exit":{"period":8,"enabled":true,"timeframe":"5m","reclaim_minutes":10,"loss_buffer_points":3.0},"trailing":null,"breakeven":{"enabled":true,"trigger_type":"points","trigger_value":10.0},"stop_loss":{"points_from_entry":-10.0},"take_profit":{"points_from_entry":20.0}},"max_open_trades":5},"qualification":{"min_qualified_trade_alert_score":49,"alert_types":{"reversals":{"enabled":true,"trade_alert_ticker":"SPX"}}}}', FALSE, FALSE, 'Backtest profile for testing');

-- Trade Alerts
INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message, icons) VALUES
  ('d90b5907-d832-41b0-ac36-f774e357c5d9', '2026-01-28T18:10:02.835730+00:00', 'SPX', 'REV', 'bullish', 6974.13, 'REV|SPX|bullish|Pinbar|91|6974.13', '🟢'),
  ('0ce494d2-8e9a-404a-9f82-9d571af6bf94', '2026-01-28T18:00:04.757545+00:00', 'SPX', 'REV', 'bullish', 6977.21, 'REV|SPX|bullish|Consolidation Breakout|65|6977.21', '🟢🚀'),
  ('00843443-304b-4f53-b222-aaf0e7450352', '2026-01-28T17:06:21.726643+00:00', 'SPX', 'REV', 'bearish', 6976.85, 'REV|SPX|bearish|Consolidation Breakdown|69|6976.85', '🔴'),
  ('e0d86c80-0101-4903-9503-2da6311954bb', '2026-01-28T15:50:01.533607+00:00', 'SPX', 'MAC', 'bearish', 6981.84, 'MAC|SPX|bearish|Death Cross|6981.84', '🔴💀'),
  ('1ef40ac2-8f84-46f0-a9f7-f83fdb0d8527', '2026-01-27T21:00:00+00:00', 'SPX', 'REV', 'bearish', 6979.97, 'REV|SPX|bearish|Consolidation Breakdown|74|6979.97', '');

-- Trade Alert Confidences
INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details, qualification_trace, created_at) VALUES
  ('44e24ad8-b72b-4544-8157-1f358ff98843', '0ce494d2-8e9a-404a-9f82-9d571af6bf94', 65, 26, '{"tags": ["level_context:+1:4_levels", "freight_train:BearAccel:-25", "conditions:weak:1.00:-15", "below_min_score:26<49"], "action": "skip", "skip_reason": "score 26 < min 49", "stop_loss_pct": 30.0, "nearest_support": null, "confluence_count": 4, "directional_bias": null, "profit_target_pct": 50.0, "nearest_resistance": null}', '{"steps": [{"check": "Level Context", "effect": "+1 (4 supportive levels)", "against": "SPX:5m21EMA", "reported_at": "2026-01-28T18:00:06.588026+00:00", "score_after": 66}, {"check": "Support Proximity", "effect": "N/A (no support levels)", "against": null, "reported_at": null, "score_after": 66}, {"check": "Resistance Proximity", "effect": "N/A (no resistance levels)", "against": null, "reported_at": null, "score_after": 66}, {"check": "Volatility Check", "effect": "Pass (66%ile)", "against": "MES1:volatility", "reported_at": "2026-01-28T18:00:02.382646+00:00", "score_after": 66}, {"check": "Freight Train Penalty", "effect": "-25 (Bullish into BearAccel)", "against": "MES1:BearAccel", "reported_at": "2026-01-28T18:00:02.382646+00:00", "score_after": 41}, {"check": "Weak Conditions", "effect": "-15 (opinion 1.0)", "against": "MES1:opinion", "reported_at": "2026-01-28T18:00:02.382646+00:00", "score_after": 26}, {"check": "Overextension", "effect": "Normal (0.5\u03c3)", "against": "MES1:overextension", "reported_at": "2026-01-28T18:00:02.382646+00:00", "score_after": 26}, {"check": "Trend Deceleration", "effect": "N/A (BearAccel)", "against": "MES1:BearAccel", "reported_at": "2026-01-28T18:00:02.382646+00:00", "score_after": 26}, {"check": "FVG Zone", "effect": "Not in aligned zone (67 zones active)", "against": null, "reported_at": null, "score_after": 26}, {"check": "Alert Time (10:00 PT)", "effect": "Recorded (no adjustment)", "against": "time:session", "reported_at": "2026-01-28T10:00:10.753223-08:00", "score_after": 26}, {"check": "Min Score Threshold", "effect": "DISQUALIFIED (26 < 49)", "against": "profile:min_qualified_trade_alert_score", "reported_at": null, "score_after": 26}], "result": {"action": "disqualified", "change": "-39", "final_confidence": 26}, "signal": {"direction": "bullish", "original_confidence": 65}}', '2026-01-28T18:00:10.755880+00:00'),
  ('1518d2d9-8564-4a50-a8a7-ce161eb89039', 'd90b5907-d832-41b0-ac36-f774e357c5d9', 91, 76, '{"tags": ["conditions:weak:1.00:-15"], "action": "trade", "skip_reason": null, "stop_loss_pct": 30.0, "nearest_support": null, "confluence_count": 3, "directional_bias": null, "profit_target_pct": 50.0, "nearest_resistance": null}', '{"steps": [{"check": "Level Context", "effect": "No effect (3 levels nearby)", "against": "SPX:5m8EMA", "reported_at": "2026-01-28T18:05:02.456800+00:00", "score_after": 91}, {"check": "Support Proximity", "effect": "N/A (no support levels)", "against": null, "reported_at": null, "score_after": 91}, {"check": "Resistance Proximity", "effect": "N/A (no resistance levels)", "against": null, "reported_at": null, "score_after": 91}, {"check": "Volatility Check", "effect": "Pass (61%ile)", "against": "MES1:volatility", "reported_at": "2026-01-28T18:10:02.424414+00:00", "score_after": 91}, {"check": "Momentum Check", "effect": "Pass (BullAccel)", "against": "MES1:BullAccel", "reported_at": "2026-01-28T18:10:02.424414+00:00", "score_after": 91}, {"check": "Weak Conditions", "effect": "-15 (opinion 1.0)", "against": "MES1:opinion", "reported_at": "2026-01-28T18:10:02.424414+00:00", "score_after": 76}, {"check": "Overextension", "effect": "Normal (0.4\u03c3)", "against": "MES1:overextension", "reported_at": "2026-01-28T18:10:02.424414+00:00", "score_after": 76}, {"check": "Trend Deceleration", "effect": "N/A (BullAccel)", "against": "MES1:BullAccel", "reported_at": "2026-01-28T18:10:02.424414+00:00", "score_after": 76}, {"check": "FVG Zone", "effect": "Not in aligned zone (67 zones active)", "against": null, "reported_at": null, "score_after": 76}, {"check": "Alert Time (10:10 PT)", "effect": "Recorded (no adjustment)", "against": "time:session", "reported_at": "2026-01-28T10:10:03.306449-08:00", "score_after": 76}, {"check": "Min Score Threshold", "effect": "QUALIFIED (76 >= 49)", "against": "profile:min_qualified_trade_alert_score", "reported_at": null, "score_after": 76}], "result": {"action": "qualified", "change": "-15", "final_confidence": 76}, "signal": {"direction": "bullish", "original_confidence": 91}}', '2026-01-28T18:10:03.307264+00:00'),
  ('12fb5ccb-b3df-41bc-a6db-898dbc9c98c7', 'e0d86c80-0101-4903-9503-2da6311954bb', 75, 95, '{"tags": ["conditions:prime:8.0:+20"], "action": "trade", "skip_reason": null, "stop_loss_pct": 30.0, "nearest_support": null, "confluence_count": 1, "directional_bias": null, "profit_target_pct": 50.0, "nearest_resistance": null}', '{"steps": [{"check": "Level Context", "effect": "No effect (1 levels nearby)", "against": "SPX:prior_close", "reported_at": "2026-01-28T15:09:18.252063+00:00", "score_after": 75}, {"check": "Support Proximity", "effect": "N/A (no support levels)", "against": null, "reported_at": null, "score_after": 75}, {"check": "Resistance Proximity", "effect": "N/A (no resistance levels)", "against": null, "reported_at": null, "score_after": 75}, {"check": "Volatility Check", "effect": "Pass (98%ile)", "against": "MES1:volatility", "reported_at": null, "score_after": 75}, {"check": "Momentum Check", "effect": "Pass (BearDecel)", "against": "MES1:BearDecel", "reported_at": null, "score_after": 75}, {"check": "Prime Conditions", "effect": "+20 (opinion 8.0)", "against": "MES1:opinion", "reported_at": null, "score_after": 95}, {"check": "Overextension", "effect": "Normal (0.6\u03c3)", "against": "MES1:overextension", "reported_at": null, "score_after": 95}, {"check": "Trend Deceleration", "effect": "N/A (BearDecel)", "against": "MES1:BearDecel", "reported_at": null, "score_after": 95}, {"check": "FVG Zone", "effect": "Not in aligned zone (2 zones active)", "against": null, "reported_at": null, "score_after": 95}, {"check": "Alert Time (08:24 PT)", "effect": "Recorded (no adjustment)", "against": "time:session", "reported_at": "2026-01-28T08:24:51.689545-08:00", "score_after": 95}, {"check": "Min Score Threshold", "effect": "QUALIFIED (95 >= 49)", "against": "profile:min_qualified_trade_alert_score", "reported_at": null, "score_after": 95}], "result": {"action": "qualified", "change": "+20", "final_confidence": 95}, "signal": {"direction": "bearish", "original_confidence": 75}}', '2026-01-28T16:24:51.690570+00:00');

-- Backtest Runs (needed for trades with backtest_run_id FK)
INSERT INTO backtest_runs (id, profile_name, config_snapshot, date_range_start, date_range_end, ticker, quantity, status, started_at, completed_at) VALUES
  ('16ca4fff-5467-4cf9-8bea-30ddee80286d', NULL, '{}', '2026-01-28', '2026-01-28', 'SPX', 10, 'completed', '2026-01-28T15:00:00+00:00', '2026-01-28T21:00:00+00:00');

-- Trades
INSERT INTO trades (id, opened_at, ticker, direction, entry_price, closed_at, exit_price, exit_reason, pnl_pct, pnl_dollars, status, breakeven_triggered, max_drawdown_pct, tags, peak_pnl_pct, entry_order_id, live, price_source, trading_account, config_snapshot, trade_alert_qualification_id, manual, limit_price, ema_reclaimed, ema_reclaim_start, backtest_run_id, approval_required, quantity, exit_settings, ema_at_open) VALUES
  ('52365775-ad5b-41b3-90ce-e3a3071d2327', '2026-01-28T18:10:03.592566+00:00', 'SPX', 'long', 6973.98, '2026-01-28T18:33:24.319077+00:00', 6974.28, 'manual', 0.00, 3.00, 'closed', FALSE, -0.04, 'conditions:weak:1.00:-15', 0.04, NULL, FALSE, 'simulated', 'TestAccount', '{"exit_settings": {"ema_exit": {"period": 8, "enabled": true, "timeframe": "5m", "reclaim_minutes": 10, "loss_buffer_points": 3.0}, "breakeven": {"enabled": true, "trigger_type": "points", "trigger_value": 10.0}, "stop_loss": {"zone_type": null, "level_name": null, "trigger_on": "tick", "zone_above": 0.0, "zone_below": 0.0, "level_offset": null, "static_price": 6963.98, "watch_ticker": "SPX", "condition_name": null, "pct_from_entry": null, "condition_value": null, "zone_entry_points": null, "invalidate_zone_above": null, "invalidate_zone_below": null}, "take_profit": {"zone_type": null, "level_name": null, "trigger_on": "tick", "zone_above": 0.0, "zone_below": 0.0, "level_offset": null, "static_price": 6993.98, "watch_ticker": "SPX", "condition_name": null, "pct_from_entry": null, "condition_value": null, "zone_entry_points": null, "invalidate_zone_above": null, "invalidate_zone_below": null}}, "max_open_trades": 5}', '1518d2d9-8564-4a50-a8a7-ce161eb89039', FALSE, NULL, FALSE, NULL, NULL, FALSE, 10, NULL, 6972.97),
  ('2619022d-8872-47a5-b66e-d87ea0550cb1', '2026-01-28T15:50:01.533607+00:00', 'SPX', 'short', 6982.19, '2026-01-28T18:10:03.514709+00:00', 6973.98, 'direction_change', 0.12, 82.10, 'closed', FALSE, -0.06, 'conditions:prime:8.0:+20', 0.20, NULL, FALSE, 'backtest', 'TestAccount', '{"exit_settings": {"ema_exit": {"period": 8, "enabled": true, "timeframe": "5m", "reclaim_minutes": 10, "loss_buffer_points": 3.0}, "breakeven": {"enabled": true, "trigger_type": "points", "trigger_value": 10.0}, "stop_loss": {"zone_type": null, "level_name": null, "trigger_on": "tick", "zone_above": 0.0, "zone_below": 0.0, "level_offset": null, "static_price": 6992.19, "watch_ticker": "SPX", "condition_name": null, "pct_from_entry": null, "condition_value": null, "zone_entry_points": null, "invalidate_zone_above": null, "invalidate_zone_below": null}, "take_profit": {"zone_type": null, "level_name": null, "trigger_on": "tick", "zone_above": 0.0, "zone_below": 0.0, "level_offset": null, "static_price": 6962.19, "watch_ticker": "SPX", "condition_name": null, "pct_from_entry": null, "condition_value": null, "zone_entry_points": null, "invalidate_zone_above": null, "invalidate_zone_below": null}}, "max_open_trades": 5}', '12fb5ccb-b3df-41bc-a6db-898dbc9c98c7', FALSE, NULL, FALSE, NULL, '16ca4fff-5467-4cf9-8bea-30ddee80286d', FALSE, 10, NULL, 6990.04);

-- Conditions
INSERT INTO conditions (id, ticker, created_at, opinion_score, overextension, momentum_state, volatility_percentile, price_deviation, volume_surge, price_structure, time_multiplier, session_progress, source) VALUES
  ('5ef3c772-dc46-4577-ba13-1fddeb92e964', 'MES1', '2026-01-28T19:30:00.413380+00:00', 1.50, 0.24, 'BearAccel', 99, 1.06, FALSE, 'TrendingUp', 1.00, 75, 'conditions-0dte'),
  ('68ab3d35-2a98-4ccd-bb81-fd4c458225e2', 'MES1', '2026-01-28T19:25:00.476246+00:00', 1.00, 0.07, 'BullAccel', 96, 0.27, FALSE, 'TrendingDn', 1.00, 74, 'conditions-0dte'),
  ('5875629e-9af5-4df0-b7d0-352c385c3297', 'MES1', '2026-01-28T19:20:08.490458+00:00', 1.00, 0.13, 'BullAccel', 88, 0.09, FALSE, 'TrendingDn', 1.00, 73, 'conditions-0dte');

-- Levels
INSERT INTO levels (id, ticker, name, display_name, price, source, tv_alert_message, created_at) VALUES
  (232916, 'SPX', '15m800EMA', '15m 800 EMA', 6899.83, 'MA', 'MA|SPX|15m800EMA|6899.8293809466', '2026-01-28T19:30:29.204324+00:00'),
  (232915, 'SPX', 'D8EMA', 'Daily 8 EMA', 6937.69, 'MA', 'MA|SPX|D8EMA|6937.6941050801', '2026-01-28T19:30:29.200883+00:00'),
  (232914, 'SPX', 'D200EMA', 'Daily 200 EMA', 6496.66, 'MA', 'MA|SPX|D200EMA|6496.6613158486', '2026-01-28T19:30:29.196642+00:00'),
  (232913, 'SPX', '5m8EMA', '5m 8 EMA', 6973.09, 'MA', 'MA|SPX|5m8EMA|6973.0924286889', '2026-01-28T19:30:29.189831+00:00'),
  (232912, 'SPX', '1m200SMA', '1m 200 SMA', 6974.61, 'MA', 'MA|SPX|1m200SMA|6974.61055', '2026-01-28T19:30:29.185701+00:00'),
  (232911, 'SPX', 'D21EMA', 'Daily 21 EMA', 6914.92, 'MA', 'MA|SPX|D21EMA|6914.915327636', '2026-01-28T19:30:29.175401+00:00'),
  (232910, 'SPX', '5m21EMA', '5m 21 EMA', 6973.76, 'MA', 'MA|SPX|5m21EMA|6973.7639250856', '2026-01-28T19:30:29.170980+00:00'),
  (232909, 'SPX', 'D50EMA', 'Daily 50 EMA', 6859.52, 'MA', 'MA|SPX|D50EMA|6859.5154147141', '2026-01-28T19:30:29.164836+00:00'),
  (232908, 'SPX', '15m150SMA', '15m 150 SMA', 6934.34, 'MA', 'MA|SPX|15m150SMA|6934.3386', '2026-01-28T19:30:29.154203+00:00'),
  (232907, 'MES1', 'rvw_d', 'Daily VWAP', 7015.06, 'RVW', 'RVW|MES1!|D|7015.0611328824', '2026-01-28T19:30:28.878098+00:00');

-- Zones
INSERT INTO zones (id, ticker, name, top_price, bottom_price, tv_alert_message, invalidated_at, created_at) VALUES
  (546, 'SPX', 'supply', 6975.39, 6972.09, 'FVGACTIVE|SPX|bull|4891.61|4877.4;bull|4957.1|4932.92;bull|4989.65|4982.78;bull|5112.31|5040.48;bull|5112.88|5106.4;bull|5133.72|5125.36;bull|5153.75|5143.55;bull|5208.49|5164.58;bull|5208.04|5158.22;bull|5249.89|5243.97;bull|5254.32|5250.55;bull|5277.59|5267.2;bull|5395.91|5291.8;bull|5411.32|5287.77;bull|5395.37|5384.19;bull|5430.01|5423.97;bull|5462.82|5458.42;bull|5529.38|5520.74;bull|5549.35|5529.52;bull|5563.06|5546.77;bull|5808.15|5665.49;bull|5804.39|5659.9;bull|5854.06|5809.85;bull|5855.73|5803.22;bull|5861.3|5854.19;bull|5889.74|5886.14;bull|5899.58|5896.34;bull|5918.72|5914.35;bull|5933.86|5930.57;bull|5979.52|5976.51;bull|5986.02|5982.94;bull|5991.52|5987.49;bull|6000.95|5993.43;bull|6021.25|6016.71;bull|6062.8|6028.78;bull|6067.51|6025.2;bull|6111.47|6094.5;bull|6111.77|6093.47;bull|6115.84|6112.44;bull|6165.91|6159.38;bull|6227.43|6222.73;bull|6275.4|6244.2;bull|6286.76|6238;bull|6384.74|6380.95;bull|6411.62|6408.56;bull|6427.1|6423.41;bull|6440.25|6437.01;bull|6560.23|6553.97;bull|6567.5|6563.75;bull|6583.54|6578.02;bull|6639.42|6604.19;bull|6652.19|6603.66;bull|6656.98|6650.78;bull|6715.24|6711.39;bull|6778.05|6726.15;bull|6774.12|6721.75;bull|6792.61|6782.8;bull|6803.06|6774.79;bull|6867.67|6832.41;bull|6935.98|6915.63;bull|6962.39|6953.28;bull|6959.15|6950.3;bear|6975.39|6972.09', NULL, '2026-01-28T17:30:01.522344+00:00'),
  (545, 'SPX', 'demand', 6994.21, 6978.78, 'FVGACTIVE|SPX|bull|4891.61|4877.4;bull|4957.1|4932.92;bull|4989.65|4982.78;bull|5112.31|5040.48;bull|5112.88|5106.4;bull|5133.72|5125.36;bull|5153.75|5143.55;bull|5208.49|5164.58;bull|5208.04|5158.22;bull|5249.89|5243.97;bull|5254.32|5250.55;bull|5277.59|5267.2;bull|5395.91|5291.8;bull|5411.32|5287.77;bull|5395.37|5384.19;bull|5430.01|5423.97;bull|5462.82|5458.42;bull|5529.38|5520.74;bull|5549.35|5529.52;bull|5563.06|5546.77;bull|5808.15|5665.49;bull|5804.39|5659.9;bull|5854.06|5809.85;bull|5855.73|5803.22;bull|5861.3|5854.19;bull|5889.74|5886.14;bull|5899.58|5896.34;bull|5918.72|5914.35;bull|5933.86|5930.57;bull|5979.52|5976.51;bull|5986.02|5982.94;bull|5991.52|5987.49;bull|6000.95|5993.43;bull|6021.25|6016.71;bull|6062.8|6028.78;bull|6067.51|6025.2;bull|6111.47|6094.5;bull|6111.77|6093.47;bull|6115.84|6112.44;bull|6165.91|6159.38;bull|6227.43|6222.73;bull|6275.4|6244.2;bull|6286.76|6238;bull|6384.74|6380.95;bull|6411.62|6408.56;bull|6427.1|6423.41;bull|6440.25|6437.01;bull|6560.23|6553.97;bull|6567.5|6563.75;bull|6583.54|6578.02;bull|6639.42|6604.19;bull|6652.19|6603.66;bull|6656.98|6650.78;bull|6715.24|6711.39;bull|6778.05|6726.15;bull|6774.12|6721.75;bull|6792.61|6782.8;bull|6803.06|6774.79;bull|6867.67|6832.41;bull|6935.98|6915.63;bull|6962.39|6953.28;bull|6959.15|6950.3;bull|6996.28|6980.67;bull|6994.21|6978.78', NULL, '2026-01-28T15:09:18.861731+00:00'),
  (544, 'SPX', 'demand', 6996.28, 6980.67, 'FVGACTIVE|SPX|bull|4891.61|4877.4;bull|4957.1|4932.92;bull|4989.65|4982.78;bull|5112.31|5040.48;bull|5112.88|5106.4;bull|5133.72|5125.36;bull|5153.75|5143.55;bull|5208.49|5164.58;bull|5208.04|5158.22;bull|5249.89|5243.97;bull|5254.32|5250.55;bull|5277.59|5267.2;bull|5395.91|5291.8;bull|5411.32|5287.77;bull|5395.37|5384.19;bull|5430.01|5423.97;bull|5462.82|5458.42;bull|5529.38|5520.74;bull|5549.35|5529.52;bull|5563.06|5546.77;bull|5808.15|5665.49;bull|5804.39|5659.9;bull|5854.06|5809.85;bull|5855.73|5803.22;bull|5861.3|5854.19;bull|5889.74|5886.14;bull|5899.58|5896.34;bull|5918.72|5914.35;bull|5933.86|5930.57;bull|5979.52|5976.51;bull|5986.02|5982.94;bull|5991.52|5987.49;bull|6000.95|5993.43;bull|6021.25|6016.71;bull|6062.8|6028.78;bull|6067.51|6025.2;bull|6111.47|6094.5;bull|6111.77|6093.47;bull|6115.84|6112.44;bull|6165.91|6159.38;bull|6227.43|6222.73;bull|6275.4|6244.2;bull|6286.76|6238;bull|6384.74|6380.95;bull|6411.62|6408.56;bull|6427.1|6423.41;bull|6440.25|6437.01;bull|6560.23|6553.97;bull|6567.5|6563.75;bull|6583.54|6578.02;bull|6639.42|6604.19;bull|6652.19|6603.66;bull|6656.98|6650.78;bull|6715.24|6711.39;bull|6778.05|6726.15;bull|6774.12|6721.75;bull|6792.61|6782.8;bull|6803.06|6774.79;bull|6867.67|6832.41;bull|6935.98|6915.63;bull|6962.39|6953.28;bull|6959.15|6950.3;bull|6996.28|6980.67', NULL, '2026-01-28T15:09:18.464095+00:00'),
  (543, 'SPX', 'demand', 6975.09, 6969.32, 'FVGACTIVE|SPX|bull|4891.61|4877.4;bull|4957.1|4932.92;bull|4989.65|4982.78;bull|5112.31|5040.48;bull|5112.88|5106.4;bull|5133.72|5125.36;bull|5153.75|5143.55;bull|5208.49|5164.58;bull|5208.04|5158.22;bull|5249.89|5243.97;bull|5254.32|5250.55;bull|5277.59|5267.2;bull|5395.91|5291.8;bull|5411.32|5287.77;bull|5395.37|5384.19;bull|5430.01|5423.97;bull|5462.82|5458.42;bull|5529.38|5520.74;bull|5549.35|5529.52;bull|5563.06|5546.77;bull|5808.15|5665.49;bull|5804.39|5659.9;bull|5854.06|5809.85;bull|5855.73|5803.22;bull|5861.3|5854.19;bull|5889.74|5886.14;bull|5899.58|5896.34;bull|5918.72|5914.35;bull|5933.86|5930.57;bull|5979.52|5976.51;bull|5986.02|5982.94;bull|5991.52|5987.49;bull|6000.95|5993.43;bull|6021.25|6016.71;bull|6062.8|6028.78;bull|6067.51|6025.2;bull|6111.47|6094.5;bull|6111.77|6093.47;bull|6115.84|6112.44;bull|6165.91|6159.38;bull|6227.43|6222.73;bull|6275.4|6244.2;bull|6286.76|6238;bull|6384.74|6380.95;bull|6411.62|6408.56;bull|6427.1|6423.41;bull|6440.25|6437.01;bull|6560.23|6553.97;bull|6567.5|6563.75;bull|6583.54|6578.02;bull|6639.42|6604.19;bull|6652.19|6603.66;bull|6656.98|6650.78;bull|6715.24|6711.39;bull|6778.05|6726.15;bull|6774.12|6721.75;bull|6792.61|6782.8;bull|6803.06|6774.79;bull|6867.67|6832.41;bull|6935.98|6915.63;bull|6962.39|6953.28;bull|6959.15|6950.3;bull|6975.09|6969.32', NULL, '2026-01-27T15:00:11.497190+00:00'),
  (542, 'SPX', 'demand', 6959.15, 6950.30, 'FVGACTIVE|SPX|bull|4891.61|4877.4;bull|4957.1|4932.92;bull|4989.65|4982.78;bull|5112.31|5040.48;bull|5112.88|5106.4;bull|5133.72|5125.36;bull|5153.75|5143.55;bull|5208.49|5164.58;bull|5208.04|5158.22;bull|5249.89|5243.97;bull|5254.32|5250.55;bull|5277.59|5267.2;bull|5395.91|5291.8;bull|5411.32|5287.77;bull|5395.37|5384.19;bull|5430.01|5423.97;bull|5462.82|5458.42;bull|5529.38|5520.74;bull|5549.35|5529.52;bull|5563.06|5546.77;bull|5808.15|5665.49;bull|5804.39|5659.9;bull|5854.06|5809.85;bull|5855.73|5803.22;bull|5861.3|5854.19;bull|5889.74|5886.14;bull|5899.58|5896.34;bull|5918.72|5914.35;bull|5933.86|5930.57;bull|5979.52|5976.51;bull|5986.02|5982.94;bull|5991.52|5987.49;bull|6000.95|5993.43;bull|6021.25|6016.71;bull|6062.8|6028.78;bull|6067.51|6025.2;bull|6111.47|6094.5;bull|6111.77|6093.47;bull|6115.84|6112.44;bull|6165.91|6159.38;bull|6227.43|6222.73;bull|6275.4|6244.2;bull|6286.76|6238;bull|6384.74|6380.95;bull|6411.62|6408.56;bull|6427.1|6423.41;bull|6440.25|6437.01;bull|6560.23|6553.97;bull|6567.5|6563.75;bull|6583.54|6578.02;bull|6639.42|6604.19;bull|6652.19|6603.66;bull|6656.98|6650.78;bull|6715.24|6711.39;bull|6778.05|6726.15;bull|6774.12|6721.75;bull|6792.61|6782.8;bull|6803.06|6774.79;bull|6867.67|6832.41;bull|6935.98|6915.63;bull|6962.39|6953.28;bull|6959.15|6950.3', NULL, '2026-01-27T14:40:01.707959+00:00');


-- Synthetic SPX zones for testing (production only has MES1 zones)
INSERT INTO zones (ticker, name, top_price, bottom_price, tv_alert_message, created_at) VALUES
  ('SPX', 'demand', 6950.00, 6945.00, 'SYNTHETIC|SPX|demand zone for testing', NOW() - INTERVAL '1 hour'),
  ('SPX', 'supply', 7000.00, 6995.00, 'SYNTHETIC|SPX|supply zone for testing', NOW() - INTERVAL '2 hours'),
  ('SPX', 'demand', 6900.00, 6895.00, 'SYNTHETIC|SPX|demand zone for testing', NOW() - INTERVAL '3 hours');
-- Gaps
INSERT INTO gaps (id, ticker, distance, direction, fill_price, tv_alert_message, filled_at, created_at) VALUES
  ('4ffe43f7-5462-4953-9c9c-b280567f3a98', 'SPX', 13.46, 'up', 6988.82, 'CAG|SPX|prior_close:6978.57|gap:13.46|gapfill:6988.82|gapdir:up', NULL, '2026-01-28T15:09:18.313468+00:00'),
  ('27b875e1-b4e1-4fba-9020-11f2a7718465', 'SPX', 9.72, 'up', 6988.81, 'CAG|SPX|prior_close:6978.57|gap:9.72|gapfill:6988.81|gapdir:up', '2026-01-28T15:09:18.310476+00:00', '2026-01-28T15:09:18.291659+00:00'),
  ('46a1bbaa-63b8-4f30-8062-079efc3e8bb9', 'SPY', 1.12, 'up', 688.73, 'CAG|SPY|prior_close:685.31|gap:1.12|gapfill:688.73|gapdir:up', NULL, '2026-01-22T14:35:00.869432+00:00');

-- Level Alerts
INSERT INTO level_alerts (id, created_at, ticker, source, level_name, level_price, current_price, distance, proximity_type, tv_alert_message, icons) VALUES
  ('cf1f216f-9eae-45a1-9d01-4e00297104c5', '2026-01-28T19:31:19.737092+00:00', 'MES1', 'KDL', 'halfback', 0.00, 0.00, 0.00, 'near', 'MES1! approaching Developing Halfback', '📍'),
  ('0a870230-0412-4d67-a711-6e0545fa17a0', '2026-01-28T19:31:19.718337+00:00', 'MES1', 'KDL', 'settlement', 0.00, 0.00, 0.00, 'near', 'MES1! approaching Settlement', '📍📏'),
  ('9947c741-588b-4012-96fb-9a2313655c8c', '2026-01-28T19:26:28.893060+00:00', 'MES1', 'KDL', 'halfback', 0.00, 0.00, 0.00, 'cross', 'MES1! crossed below Prior Halfback', 'ℹ️');


-- Dynamic date adjustments for time-sensitive tests
-- Updates closed trades to appear as closed TODAY
UPDATE trades SET closed_at = NOW() - INTERVAL '1 hour'
WHERE status = 'closed' AND closed_at IS NOT NULL;
-- Note: conditions timestamps are kept as-is to avoid unique constraint violations
-- The original timestamps should be preserved for test reproducibility

-- MES1 prices for 2025-01-15 (sampled every 5 minutes during market hours)
-- Added for futures backtest tests (TestBacktestFuturesInstrumentType)
INSERT INTO prices (created_at, ticker, price, source) VALUES
  ('2025-01-15 14:30:00+00', 'MES1', 5967.00, 'THETADATA'),
  ('2025-01-15 14:35:00+00', 'MES1', 5968.50, 'THETADATA'),
  ('2025-01-15 14:40:00+00', 'MES1', 5963.25, 'THETADATA'),
  ('2025-01-15 14:45:00+00', 'MES1', 5974.00, 'THETADATA'),
  ('2025-01-15 14:50:00+00', 'MES1', 5982.50, 'THETADATA'),
  ('2025-01-15 14:55:00+00', 'MES1', 5975.75, 'THETADATA'),
  ('2025-01-15 15:00:00+00', 'MES1', 5980.75, 'THETADATA'),
  ('2025-01-15 15:05:00+00', 'MES1', 5983.75, 'THETADATA'),
  ('2025-01-15 15:10:00+00', 'MES1', 5982.75, 'THETADATA'),
  ('2025-01-15 15:15:00+00', 'MES1', 5984.25, 'THETADATA'),
  ('2025-01-15 15:20:00+00', 'MES1', 5990.50, 'THETADATA'),
  ('2025-01-15 15:25:00+00', 'MES1', 5987.25, 'THETADATA'),
  ('2025-01-15 15:30:00+00', 'MES1', 5985.50, 'THETADATA'),
  ('2025-01-15 15:35:00+00', 'MES1', 5983.25, 'THETADATA'),
  ('2025-01-15 15:40:00+00', 'MES1', 5978.50, 'THETADATA'),
  ('2025-01-15 15:45:00+00', 'MES1', 5979.00, 'THETADATA'),
  ('2025-01-15 15:50:00+00', 'MES1', 5975.25, 'THETADATA'),
  ('2025-01-15 15:55:00+00', 'MES1', 5978.50, 'THETADATA'),
  ('2025-01-15 16:00:00+00', 'MES1', 5974.25, 'THETADATA'),
  ('2025-01-15 16:05:00+00', 'MES1', 5978.75, 'THETADATA'),
  ('2025-01-15 16:10:00+00', 'MES1', 5975.75, 'THETADATA'),
  ('2025-01-15 16:15:00+00', 'MES1', 5977.00, 'THETADATA'),
  ('2025-01-15 16:20:00+00', 'MES1', 5973.25, 'THETADATA'),
  ('2025-01-15 16:25:00+00', 'MES1', 5974.25, 'THETADATA'),
  ('2025-01-15 16:30:00+00', 'MES1', 5971.25, 'THETADATA'),
  ('2025-01-15 16:35:00+00', 'MES1', 5959.50, 'THETADATA'),
  ('2025-01-15 16:40:00+00', 'MES1', 5964.25, 'THETADATA'),
  ('2025-01-15 16:45:00+00', 'MES1', 5959.50, 'THETADATA'),
  ('2025-01-15 16:50:00+00', 'MES1', 5961.25, 'THETADATA'),
  ('2025-01-15 16:55:00+00', 'MES1', 5959.50, 'THETADATA'),
  ('2025-01-15 17:00:00+00', 'MES1', 5961.25, 'THETADATA'),
  ('2025-01-15 17:05:00+00', 'MES1', 5965.00, 'THETADATA'),
  ('2025-01-15 17:10:00+00', 'MES1', 5970.00, 'THETADATA'),
  ('2025-01-15 17:15:00+00', 'MES1', 5970.50, 'THETADATA'),
  ('2025-01-15 17:20:00+00', 'MES1', 5968.25, 'THETADATA'),
  ('2025-01-15 17:25:00+00', 'MES1', 5967.75, 'THETADATA'),
  ('2025-01-15 17:30:00+00', 'MES1', 5972.00, 'THETADATA'),
  ('2025-01-15 17:35:00+00', 'MES1', 5975.50, 'THETADATA'),
  ('2025-01-15 17:40:00+00', 'MES1', 5978.75, 'THETADATA'),
  ('2025-01-15 17:45:00+00', 'MES1', 5979.50, 'THETADATA'),
  ('2025-01-15 17:50:00+00', 'MES1', 5979.00, 'THETADATA'),
  ('2025-01-15 17:55:00+00', 'MES1', 5976.75, 'THETADATA'),
  ('2025-01-15 18:00:00+00', 'MES1', 5971.25, 'THETADATA'),
  ('2025-01-15 18:05:00+00', 'MES1', 5977.75, 'THETADATA'),
  ('2025-01-15 18:10:00+00', 'MES1', 5975.50, 'THETADATA'),
  ('2025-01-15 18:15:00+00', 'MES1', 5977.75, 'THETADATA'),
  ('2025-01-15 18:20:00+00', 'MES1', 5981.25, 'THETADATA'),
  ('2025-01-15 18:25:00+00', 'MES1', 5981.25, 'THETADATA'),
  ('2025-01-15 18:30:00+00', 'MES1', 5984.00, 'THETADATA'),
  ('2025-01-15 18:35:00+00', 'MES1', 5984.25, 'THETADATA'),
  ('2025-01-15 18:40:00+00', 'MES1', 5983.50, 'THETADATA'),
  ('2025-01-15 18:45:00+00', 'MES1', 5985.50, 'THETADATA'),
  ('2025-01-15 18:50:00+00', 'MES1', 5985.50, 'THETADATA'),
  ('2025-01-15 18:55:00+00', 'MES1', 5988.00, 'THETADATA'),
  ('2025-01-15 19:00:00+00', 'MES1', 5986.75, 'THETADATA'),
  ('2025-01-15 19:05:00+00', 'MES1', 5988.50, 'THETADATA'),
  ('2025-01-15 19:10:00+00', 'MES1', 5987.75, 'THETADATA'),
  ('2025-01-15 19:15:00+00', 'MES1', 5989.00, 'THETADATA'),
  ('2025-01-15 19:20:00+00', 'MES1', 5988.25, 'THETADATA'),
  ('2025-01-15 19:25:00+00', 'MES1', 5986.50, 'THETADATA'),
  ('2025-01-15 19:30:00+00', 'MES1', 5992.75, 'THETADATA'),
  ('2025-01-15 19:35:00+00', 'MES1', 5993.50, 'THETADATA'),
  ('2025-01-15 19:40:00+00', 'MES1', 5998.00, 'THETADATA'),
  ('2025-01-15 19:45:00+00', 'MES1', 5993.25, 'THETADATA'),
  ('2025-01-15 19:50:00+00', 'MES1', 5994.50, 'THETADATA'),
  ('2025-01-15 19:55:00+00', 'MES1', 5996.75, 'THETADATA'),
  ('2025-01-15 20:00:00+00', 'MES1', 5996.25, 'THETADATA'),
  ('2025-01-15 20:05:00+00', 'MES1', 5995.50, 'THETADATA'),
  ('2025-01-15 20:10:00+00', 'MES1', 5996.75, 'THETADATA'),
  ('2025-01-15 20:15:00+00', 'MES1', 5998.75, 'THETADATA'),
  ('2025-01-15 20:20:00+00', 'MES1', 5997.75, 'THETADATA'),
  ('2025-01-15 20:25:00+00', 'MES1', 5999.25, 'THETADATA'),
  ('2025-01-15 20:30:00+00', 'MES1', 5997.75, 'THETADATA'),
  ('2025-01-15 20:35:00+00', 'MES1', 5999.25, 'THETADATA'),
  ('2025-01-15 20:40:00+00', 'MES1', 5995.25, 'THETADATA'),
  ('2025-01-15 20:45:00+00', 'MES1', 5995.00, 'THETADATA'),
  ('2025-01-15 20:50:00+00', 'MES1', 5992.75, 'THETADATA'),
  ('2025-01-15 20:55:00+00', 'MES1', 5993.25, 'THETADATA'),
  ('2025-01-15 21:00:00+00', 'MES1', 5988.50, 'THETADATA');

-- MES1 trade alerts for 2025-01-15 (synthetic for backtest tests)
-- Bullish alert at session low, Bearish alert at session high
INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message, icons) VALUES
  ('a1111111-1111-1111-1111-111111111111', '2025-01-15T16:45:00+00:00', 'MES1', 'REV', 'bullish', 5959.50, 'REV|MES1!|bullish|Pinbar|75|5959.50', '🟢'),
  ('a2222222-2222-2222-2222-222222222222', '2025-01-15T19:40:00+00:00', 'MES1', 'REV', 'bearish', 5998.00, 'REV|MES1!|bearish|Pinbar|70|5998.00', '🔴');

-- SPX trade alerts for 2025-01-15 (for cross_ticker and default profile tests)
-- Format: REV|ticker|direction|pattern|confidence|price
INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message, icons) VALUES
  ('42b04d06-4906-4558-99e7-db9a77630541', '2025-01-15T16:30:00+00:00', 'SPX', 'REV', 'bearish', 5931.29, 'REV|SPX|bearish|Consolidation Breakdown|69|5931.29', '🔴'),
  ('e7d5b8ef-67fc-4dc6-baa5-1c5d42b8c0b8', '2025-01-15T19:25:00+00:00', 'SPX', 'REV', 'bullish', 5946.22, 'REV|SPX|bullish|Consolidation Breakout|69|5946.22', '🟢'),
  ('33852ed5-9033-4b74-acd8-16949d5db303', '2025-01-15T20:50:00+00:00', 'SPX', 'REV', 'bearish', 5957.39, 'REV|SPX|bearish|Multi-Candle Reversal|85|5957.39', '🔴'),
  ('5e7225e3-955a-494c-8a37-66d7ca5ad541', '2025-01-15T20:55:00+00:00', 'SPX', 'REV', 'bearish', 5954.95, 'REV|SPX|bearish|Multi-Candle Reversal|85|5954.95', '🔴');

-- SPX prices for 2025-01-15 (copied from MES1, same underlying index)
-- Added for DEFAULT profile tests that use SPX position
INSERT INTO prices (created_at, ticker, price, source) VALUES
  ('2025-01-15 14:30:00+00', 'SPX', 5967.00, 'THETADATA'),
  ('2025-01-15 14:35:00+00', 'SPX', 5968.50, 'THETADATA'),
  ('2025-01-15 14:40:00+00', 'SPX', 5963.25, 'THETADATA'),
  ('2025-01-15 14:45:00+00', 'SPX', 5974.00, 'THETADATA'),
  ('2025-01-15 14:50:00+00', 'SPX', 5982.50, 'THETADATA'),
  ('2025-01-15 14:55:00+00', 'SPX', 5975.75, 'THETADATA'),
  ('2025-01-15 15:00:00+00', 'SPX', 5980.75, 'THETADATA'),
  ('2025-01-15 15:05:00+00', 'SPX', 5983.75, 'THETADATA'),
  ('2025-01-15 15:10:00+00', 'SPX', 5982.75, 'THETADATA'),
  ('2025-01-15 15:15:00+00', 'SPX', 5984.25, 'THETADATA'),
  ('2025-01-15 15:20:00+00', 'SPX', 5990.50, 'THETADATA'),
  ('2025-01-15 15:25:00+00', 'SPX', 5987.25, 'THETADATA'),
  ('2025-01-15 15:30:00+00', 'SPX', 5985.50, 'THETADATA'),
  ('2025-01-15 15:35:00+00', 'SPX', 5983.25, 'THETADATA'),
  ('2025-01-15 15:40:00+00', 'SPX', 5978.50, 'THETADATA'),
  ('2025-01-15 15:45:00+00', 'SPX', 5979.00, 'THETADATA'),
  ('2025-01-15 15:50:00+00', 'SPX', 5975.25, 'THETADATA'),
  ('2025-01-15 15:55:00+00', 'SPX', 5978.50, 'THETADATA'),
  ('2025-01-15 16:00:00+00', 'SPX', 5974.25, 'THETADATA'),
  ('2025-01-15 16:05:00+00', 'SPX', 5978.75, 'THETADATA'),
  ('2025-01-15 16:10:00+00', 'SPX', 5975.75, 'THETADATA'),
  ('2025-01-15 16:15:00+00', 'SPX', 5977.00, 'THETADATA'),
  ('2025-01-15 16:20:00+00', 'SPX', 5973.25, 'THETADATA'),
  ('2025-01-15 16:25:00+00', 'SPX', 5974.25, 'THETADATA'),
  ('2025-01-15 16:30:00+00', 'SPX', 5971.25, 'THETADATA'),
  ('2025-01-15 16:35:00+00', 'SPX', 5959.50, 'THETADATA'),
  ('2025-01-15 16:40:00+00', 'SPX', 5964.25, 'THETADATA'),
  ('2025-01-15 16:45:00+00', 'SPX', 5959.50, 'THETADATA'),
  ('2025-01-15 16:50:00+00', 'SPX', 5961.25, 'THETADATA'),
  ('2025-01-15 16:55:00+00', 'SPX', 5959.50, 'THETADATA'),
  ('2025-01-15 17:00:00+00', 'SPX', 5961.25, 'THETADATA'),
  ('2025-01-15 17:05:00+00', 'SPX', 5965.00, 'THETADATA'),
  ('2025-01-15 17:10:00+00', 'SPX', 5970.00, 'THETADATA'),
  ('2025-01-15 17:15:00+00', 'SPX', 5970.50, 'THETADATA'),
  ('2025-01-15 17:20:00+00', 'SPX', 5968.25, 'THETADATA'),
  ('2025-01-15 17:25:00+00', 'SPX', 5967.75, 'THETADATA'),
  ('2025-01-15 17:30:00+00', 'SPX', 5972.00, 'THETADATA'),
  ('2025-01-15 17:35:00+00', 'SPX', 5975.50, 'THETADATA'),
  ('2025-01-15 17:40:00+00', 'SPX', 5978.75, 'THETADATA'),
  ('2025-01-15 17:45:00+00', 'SPX', 5979.50, 'THETADATA'),
  ('2025-01-15 17:50:00+00', 'SPX', 5979.00, 'THETADATA'),
  ('2025-01-15 17:55:00+00', 'SPX', 5976.75, 'THETADATA'),
  ('2025-01-15 18:00:00+00', 'SPX', 5971.25, 'THETADATA'),
  ('2025-01-15 18:05:00+00', 'SPX', 5977.75, 'THETADATA'),
  ('2025-01-15 18:10:00+00', 'SPX', 5975.50, 'THETADATA'),
  ('2025-01-15 18:15:00+00', 'SPX', 5977.75, 'THETADATA'),
  ('2025-01-15 18:20:00+00', 'SPX', 5981.25, 'THETADATA'),
  ('2025-01-15 18:25:00+00', 'SPX', 5981.25, 'THETADATA'),
  ('2025-01-15 18:30:00+00', 'SPX', 5984.00, 'THETADATA'),
  ('2025-01-15 18:35:00+00', 'SPX', 5984.25, 'THETADATA'),
  ('2025-01-15 18:40:00+00', 'SPX', 5983.50, 'THETADATA'),
  ('2025-01-15 18:45:00+00', 'SPX', 5985.50, 'THETADATA'),
  ('2025-01-15 18:50:00+00', 'SPX', 5985.50, 'THETADATA'),
  ('2025-01-15 18:55:00+00', 'SPX', 5988.00, 'THETADATA'),
  ('2025-01-15 19:00:00+00', 'SPX', 5986.75, 'THETADATA'),
  ('2025-01-15 19:05:00+00', 'SPX', 5988.50, 'THETADATA'),
  ('2025-01-15 19:10:00+00', 'SPX', 5987.75, 'THETADATA'),
  ('2025-01-15 19:15:00+00', 'SPX', 5989.00, 'THETADATA'),
  ('2025-01-15 19:20:00+00', 'SPX', 5988.25, 'THETADATA'),
  ('2025-01-15 19:25:00+00', 'SPX', 5986.50, 'THETADATA'),
  ('2025-01-15 19:30:00+00', 'SPX', 5992.75, 'THETADATA'),
  ('2025-01-15 19:35:00+00', 'SPX', 5993.50, 'THETADATA'),
  ('2025-01-15 19:40:00+00', 'SPX', 5998.00, 'THETADATA'),
  ('2025-01-15 19:45:00+00', 'SPX', 5993.25, 'THETADATA'),
  ('2025-01-15 19:50:00+00', 'SPX', 5994.50, 'THETADATA'),
  ('2025-01-15 19:55:00+00', 'SPX', 5996.75, 'THETADATA'),
  ('2025-01-15 20:00:00+00', 'SPX', 5996.25, 'THETADATA'),
  ('2025-01-15 20:05:00+00', 'SPX', 5995.50, 'THETADATA'),
  ('2025-01-15 20:10:00+00', 'SPX', 5996.75, 'THETADATA'),
  ('2025-01-15 20:15:00+00', 'SPX', 5998.75, 'THETADATA'),
  ('2025-01-15 20:20:00+00', 'SPX', 5997.75, 'THETADATA'),
  ('2025-01-15 20:25:00+00', 'SPX', 5999.25, 'THETADATA'),
  ('2025-01-15 20:30:00+00', 'SPX', 5997.75, 'THETADATA'),
  ('2025-01-15 20:35:00+00', 'SPX', 5999.25, 'THETADATA'),
  ('2025-01-15 20:40:00+00', 'SPX', 5995.25, 'THETADATA'),
  ('2025-01-15 20:45:00+00', 'SPX', 5995.00, 'THETADATA'),
  ('2025-01-15 20:50:00+00', 'SPX', 5992.75, 'THETADATA'),
  ('2025-01-15 20:55:00+00', 'SPX', 5993.25, 'THETADATA'),
  ('2025-01-15 21:00:00+00', 'SPX', 5988.50, 'THETADATA');

-- MES1 prices for 2026-01-12 (sampled every 5 minutes during market hours)
-- Added for backtest tests that require MES1 price data
INSERT INTO prices (created_at, ticker, price, source) VALUES
  ('2026-01-12 14:30:00+00', 'MES1', 6970.50, 'THETADATA'),
  ('2026-01-12 14:35:00+00', 'MES1', 6981.75, 'THETADATA'),
  ('2026-01-12 14:40:00+00', 'MES1', 6991.00, 'THETADATA'),
  ('2026-01-12 14:45:00+00', 'MES1', 6991.25, 'THETADATA'),
  ('2026-01-12 14:50:00+00', 'MES1', 6993.75, 'THETADATA'),
  ('2026-01-12 14:55:00+00', 'MES1', 6997.75, 'THETADATA'),
  ('2026-01-12 15:00:00+00', 'MES1', 7000.00, 'THETADATA'),
  ('2026-01-12 15:05:00+00', 'MES1', 6996.75, 'THETADATA'),
  ('2026-01-12 15:10:00+00', 'MES1', 6995.00, 'THETADATA'),
  ('2026-01-12 15:15:00+00', 'MES1', 6996.50, 'THETADATA'),
  ('2026-01-12 15:20:00+00', 'MES1', 6998.25, 'THETADATA'),
  ('2026-01-12 15:25:00+00', 'MES1', 6999.00, 'THETADATA'),
  ('2026-01-12 15:30:00+00', 'MES1', 6999.25, 'THETADATA'),
  ('2026-01-12 15:35:00+00', 'MES1', 6995.25, 'THETADATA'),
  ('2026-01-12 15:40:00+00', 'MES1', 6997.75, 'THETADATA'),
  ('2026-01-12 15:45:00+00', 'MES1', 6997.25, 'THETADATA'),
  ('2026-01-12 15:50:00+00', 'MES1', 6997.75, 'THETADATA'),
  ('2026-01-12 15:55:00+00', 'MES1', 7001.25, 'THETADATA'),
  ('2026-01-12 16:00:00+00', 'MES1', 7003.00, 'THETADATA'),
  ('2026-01-12 16:05:00+00', 'MES1', 7002.75, 'THETADATA'),
  ('2026-01-12 16:10:00+00', 'MES1', 7004.75, 'THETADATA'),
  ('2026-01-12 16:15:00+00', 'MES1', 7008.00, 'THETADATA'),
  ('2026-01-12 16:20:00+00', 'MES1', 7009.75, 'THETADATA'),
  ('2026-01-12 16:25:00+00', 'MES1', 7008.25, 'THETADATA'),
  ('2026-01-12 16:30:00+00', 'MES1', 7006.50, 'THETADATA'),
  ('2026-01-12 16:35:00+00', 'MES1', 7007.50, 'THETADATA'),
  ('2026-01-12 16:40:00+00', 'MES1', 7008.25, 'THETADATA'),
  ('2026-01-12 16:45:00+00', 'MES1', 7007.25, 'THETADATA'),
  ('2026-01-12 16:50:00+00', 'MES1', 7010.75, 'THETADATA'),
  ('2026-01-12 16:55:00+00', 'MES1', 7011.50, 'THETADATA'),
  ('2026-01-12 17:00:00+00', 'MES1', 7009.50, 'THETADATA'),
  ('2026-01-12 17:05:00+00', 'MES1', 7011.00, 'THETADATA'),
  ('2026-01-12 17:10:00+00', 'MES1', 7008.00, 'THETADATA'),
  ('2026-01-12 17:15:00+00', 'MES1', 7010.00, 'THETADATA'),
  ('2026-01-12 17:25:00+00', 'MES1', 7007.25, 'THETADATA'),
  ('2026-01-12 17:30:00+00', 'MES1', 7009.25, 'THETADATA'),
  ('2026-01-12 17:35:00+00', 'MES1', 7007.75, 'THETADATA'),
  ('2026-01-12 17:40:00+00', 'MES1', 7005.50, 'THETADATA'),
  ('2026-01-12 17:45:00+00', 'MES1', 7008.50, 'THETADATA'),
  ('2026-01-12 17:50:00+00', 'MES1', 7009.50, 'THETADATA'),
  ('2026-01-12 17:55:00+00', 'MES1', 7011.25, 'THETADATA'),
  ('2026-01-12 18:00:00+00', 'MES1', 7010.75, 'THETADATA'),
  ('2026-01-12 18:05:00+00', 'MES1', 7013.25, 'THETADATA'),
  ('2026-01-12 18:10:00+00', 'MES1', 7014.00, 'THETADATA'),
  ('2026-01-12 18:15:00+00', 'MES1', 7013.25, 'THETADATA'),
  ('2026-01-12 18:20:00+00', 'MES1', 7013.50, 'THETADATA'),
  ('2026-01-12 18:25:00+00', 'MES1', 7015.00, 'THETADATA'),
  ('2026-01-12 18:30:00+00', 'MES1', 7015.25, 'THETADATA'),
  ('2026-01-12 18:35:00+00', 'MES1', 7014.00, 'THETADATA'),
  ('2026-01-12 18:40:00+00', 'MES1', 7014.75, 'THETADATA'),
  ('2026-01-12 18:45:00+00', 'MES1', 7014.75, 'THETADATA'),
  ('2026-01-12 18:55:00+00', 'MES1', 7015.75, 'THETADATA'),
  ('2026-01-12 19:00:00+00', 'MES1', 7016.00, 'THETADATA'),
  ('2026-01-12 19:10:00+00', 'MES1', 7016.00, 'THETADATA'),
  ('2026-01-12 19:15:00+00', 'MES1', 7016.75, 'THETADATA'),
  ('2026-01-12 19:20:00+00', 'MES1', 7017.50, 'THETADATA'),
  ('2026-01-12 19:25:00+00', 'MES1', 7017.75, 'THETADATA'),
  ('2026-01-12 19:30:00+00', 'MES1', 7017.00, 'THETADATA'),
  ('2026-01-12 19:35:00+00', 'MES1', 7021.00, 'THETADATA'),
  ('2026-01-12 19:40:00+00', 'MES1', 7020.00, 'THETADATA'),
  ('2026-01-12 19:45:00+00', 'MES1', 7020.50, 'THETADATA'),
  ('2026-01-12 19:50:00+00', 'MES1', 7022.25, 'THETADATA'),
  ('2026-01-12 19:55:00+00', 'MES1', 7023.00, 'THETADATA'),
  ('2026-01-12 20:00:00+00', 'MES1', 7023.50, 'THETADATA'),
  ('2026-01-12 20:05:00+00', 'MES1', 7022.25, 'THETADATA'),
  ('2026-01-12 20:10:00+00', 'MES1', 7022.50, 'THETADATA'),
  ('2026-01-12 20:15:00+00', 'MES1', 7020.25, 'THETADATA'),
  ('2026-01-12 20:20:00+00', 'MES1', 7019.00, 'THETADATA'),
  ('2026-01-12 20:25:00+00', 'MES1', 7016.50, 'THETADATA'),
  ('2026-01-12 20:30:00+00', 'MES1', 7017.00, 'THETADATA'),
  ('2026-01-12 20:35:00+00', 'MES1', 7017.75, 'THETADATA'),
  ('2026-01-12 20:40:00+00', 'MES1', 7017.00, 'THETADATA'),
  ('2026-01-12 20:45:00+00', 'MES1', 7017.25, 'THETADATA'),
  ('2026-01-12 20:50:00+00', 'MES1', 7017.75, 'THETADATA'),
  ('2026-01-12 20:55:00+00', 'MES1', 7019.00, 'THETADATA'),
  ('2026-01-12 21:00:00+00', 'MES1', 7015.75, 'THETADATA');

-- SPX levels for 2026-01-12 (latest snapshot of each level)
-- Added for levels tests that require 2026-01-12 data
INSERT INTO levels (id, ticker, name, display_name, price, source, tv_alert_message, created_at) VALUES
  (121927, 'SPX', '15m150SMA', '15m 150 SMA', 6942.68, 'MA', 'MA|SPX|15m150SMA|6942.6797333333', '2026-01-12 21:06:00.194668+00'),
  (121925, 'SPX', '15m800EMA', '15m 800 EMA', 6868.34, 'MA', 'MA|SPX|15m800EMA|6868.3439512858', '2026-01-12 21:06:00.156767+00'),
  (121924, 'SPX', '1m200SMA', '1m 200 SMA', 6978.12, 'MA', 'MA|SPX|1m200SMA|6978.1157500002', '2026-01-12 21:06:00.148442+00'),
  (121928, 'SPX', '5m21EMA', '5m 21 EMA', 6979.40, 'MA', 'MA|SPX|5m21EMA|6979.4041040252', '2026-01-12 21:06:00.214685+00'),
  (121926, 'SPX', '5m8EMA', '5m 8 EMA', 6979.21, 'MA', 'MA|SPX|5m8EMA|6979.2123185177', '2026-01-12 21:06:00.159023+00'),
  (121931, 'SPX', 'D200EMA', 'Daily 200 EMA', 6446.86, 'MA', 'MA|SPX|D200EMA|6446.8628565866', '2026-01-12 21:06:00.394025+00'),
  (121930, 'SPX', 'D21EMA', 'Daily 21 EMA', 6889.77, 'MA', 'MA|SPX|D21EMA|6889.7704731664', '2026-01-12 21:06:00.247379+00'),
  (121923, 'SPX', 'D50EMA', 'Daily 50 EMA', 6822.78, 'MA', 'MA|SPX|D50EMA|6822.7801402706', '2026-01-12 21:06:00.142481+00'),
  (121929, 'SPX', 'D8EMA', 'Daily 8 EMA', 6931.55, 'MA', 'MA|SPX|D8EMA|6931.5549439096', '2026-01-12 21:06:00.221039+00');

COMMIT;
