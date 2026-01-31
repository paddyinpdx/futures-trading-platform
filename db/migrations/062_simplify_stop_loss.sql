-- Migration: Simplify stop_loss from ExitCondition object to simple float
--
-- Before: stop_loss was an ExitCondition object with 14 fields:
--   {"watch_ticker": "MES1", "points_from_entry": -10, "zone_above": 2.0, ...}
--
-- After: stop_loss is a simple float (points from entry):
--   -10.0
--
-- Sign convention:
--   Negative = against the trade direction (normal stop loss), e.g., -10
--   Positive = in favor of the trade (profit protection), e.g., +5

-- Update trading_profiles: convert stop_loss object to float
UPDATE trading_profiles
SET settings = jsonb_set(
  settings,
  '{management,exit_settings,stop_loss}',
  to_jsonb(
    COALESCE(
      (settings->'management'->'exit_settings'->'stop_loss'->'points_from_entry')::float,
      -10.0  -- default if not set
    )
  )
)
WHERE settings->'management'->'exit_settings'->'stop_loss' IS NOT NULL
  AND jsonb_typeof(settings->'management'->'exit_settings'->'stop_loss') = 'object';

-- Update trades: convert stop_loss in exit_settings (for open trades)
-- Note: Closed trades keep their historical data intact
UPDATE trades
SET exit_settings = jsonb_set(
  exit_settings,
  '{stop_loss}',
  to_jsonb(
    COALESCE(
      (exit_settings->'stop_loss'->'points_from_entry')::float,
      -10.0
    )
  )
)
WHERE exit_settings->'stop_loss' IS NOT NULL
  AND jsonb_typeof(exit_settings->'stop_loss') = 'object'
  AND status = 'open';
