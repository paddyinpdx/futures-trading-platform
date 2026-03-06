-- Migration 102: Restructure stop loss settings
--
-- Moves:
--   exit_settings.stop_loss_points → exit_settings.stop_loss.initial
--   exit_settings.take_profit.tighter_stop → exit_settings.stop_loss.tighter
--
-- Applies to: trading_profiles.settings, backtest_runs.config_snapshot, trades.exit_settings

SET search_path TO public;

-- =============================================
-- 1. trading_profiles.settings JSONB
-- =============================================

-- Migrate stop_loss_points → stop_loss.initial
UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{management,exit_settings,stop_loss}',
    jsonb_build_object('initial', settings->'management'->'exit_settings'->'stop_loss_points')
)
WHERE settings->'management'->'exit_settings' ? 'stop_loss_points'
  AND settings->'management'->'exit_settings'->'stop_loss_points' IS NOT NULL;

-- Migrate take_profit.tighter_stop → stop_loss.tighter
UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{management,exit_settings,stop_loss,tighter}',
    settings->'management'->'exit_settings'->'take_profit'->'tighter_stop'
)
WHERE settings->'management'->'exit_settings'->'take_profit' ? 'tighter_stop'
  AND settings->'management'->'exit_settings'->'take_profit'->'tighter_stop' IS NOT NULL;

-- Remove old keys
UPDATE trading_profiles
SET settings = settings #- '{management,exit_settings,stop_loss_points}'
WHERE settings->'management'->'exit_settings' ? 'stop_loss_points';

UPDATE trading_profiles
SET settings = settings #- '{management,exit_settings,take_profit,tighter_stop}'
WHERE settings->'management'->'exit_settings'->'take_profit' ? 'tighter_stop';

-- =============================================
-- 2. backtest_runs.config_snapshot JSONB
-- =============================================

UPDATE backtest_runs
SET config_snapshot = jsonb_set(
    config_snapshot,
    '{management,exit_settings,stop_loss}',
    jsonb_build_object('initial', config_snapshot->'management'->'exit_settings'->'stop_loss_points')
)
WHERE config_snapshot->'management'->'exit_settings' ? 'stop_loss_points'
  AND config_snapshot->'management'->'exit_settings'->'stop_loss_points' IS NOT NULL;

UPDATE backtest_runs
SET config_snapshot = jsonb_set(
    config_snapshot,
    '{management,exit_settings,stop_loss,tighter}',
    config_snapshot->'management'->'exit_settings'->'take_profit'->'tighter_stop'
)
WHERE config_snapshot->'management'->'exit_settings'->'take_profit' ? 'tighter_stop'
  AND config_snapshot->'management'->'exit_settings'->'take_profit'->'tighter_stop' IS NOT NULL;

UPDATE backtest_runs
SET config_snapshot = config_snapshot #- '{management,exit_settings,stop_loss_points}'
WHERE config_snapshot->'management'->'exit_settings' ? 'stop_loss_points';

UPDATE backtest_runs
SET config_snapshot = config_snapshot #- '{management,exit_settings,take_profit,tighter_stop}'
WHERE config_snapshot->'management'->'exit_settings'->'take_profit' ? 'tighter_stop';

-- =============================================
-- 3. trades.exit_settings JSONB (per-trade resolved settings)
-- =============================================

-- Migrate stop_loss_points → stop_loss.initial
UPDATE trades
SET exit_settings = jsonb_set(
    exit_settings,
    '{stop_loss}',
    jsonb_build_object('initial', exit_settings->'stop_loss_points')
)
WHERE exit_settings ? 'stop_loss_points'
  AND exit_settings->'stop_loss_points' IS NOT NULL;

-- Migrate take_profit.tighter_stop → stop_loss.tighter
UPDATE trades
SET exit_settings = jsonb_set(
    exit_settings,
    '{stop_loss,tighter}',
    exit_settings->'take_profit'->'tighter_stop'
)
WHERE exit_settings->'take_profit' ? 'tighter_stop'
  AND exit_settings->'take_profit'->'tighter_stop' IS NOT NULL;

-- Remove old keys
UPDATE trades
SET exit_settings = exit_settings - 'stop_loss_points'
WHERE exit_settings ? 'stop_loss_points';

UPDATE trades
SET exit_settings = jsonb_set(
    exit_settings,
    '{take_profit}',
    (exit_settings->'take_profit')::jsonb - 'tighter_stop'
)
WHERE exit_settings->'take_profit' ? 'tighter_stop';
