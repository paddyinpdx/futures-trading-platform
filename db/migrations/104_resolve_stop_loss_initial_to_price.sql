-- Migration 104: Resolve stop_loss.initial (points) to stop_loss.price (absolute)
--
-- All trades stored stop_loss.initial (points against entry). The code now
-- resolves to stop_loss.price at trade creation time. This migration backfills
-- existing trades and removes the initial field from trade exit_settings.
--
-- Profile configs and backtest_runs.config_snapshot keep stop_loss.initial
-- (it's the template value in points). Only trades get resolved to price.

SET search_path TO public;

-- 1. Resolve initial → price on trades (long/bullish: entry - initial, short/bearish: entry + initial)
UPDATE trades
SET exit_settings = jsonb_set(
    exit_settings,
    '{stop_loss,price}',
    to_jsonb(
        CASE
            WHEN direction IN ('long', 'bullish')
            THEN (entry_price::numeric - (exit_settings->'stop_loss'->>'initial')::numeric)
            ELSE (entry_price::numeric + (exit_settings->'stop_loss'->>'initial')::numeric)
        END
    )
)
WHERE exit_settings->'stop_loss' ? 'initial'
  AND exit_settings->'stop_loss'->>'initial' IS NOT NULL
  AND NOT (exit_settings->'stop_loss' ? 'price');

-- 2. Remove initial from trade exit_settings (no longer needed on trades)
UPDATE trades
SET exit_settings = jsonb_set(
    exit_settings,
    '{stop_loss}',
    (exit_settings->'stop_loss')::jsonb - 'initial'
)
WHERE exit_settings->'stop_loss' ? 'initial';
