-- Phase 4 sub-chunk 4a (B3.6): rename stop-management exit_reason values
-- so the wire labels match the operator-facing UI labels.
--
--   stop_on_tp      -> tighten_on_tp           ("Tighten on TP")
--   auto_tightened  -> tighten_on_in_profit    ("Tighten on In-Profit")
--   tighter_stop    -> tighten_on_in_profit    (SIM/backtest SL-fill path —
--                                               same trigger, different code path
--                                               than auto_tightened)
--
-- stale_trade_be stays unchanged (it is also a tightening trigger — just
-- time-based instead of profit-based — but the existing label is already
-- correct end-to-end). pre_on_be is unchanged (separate trigger, not in
-- B3.6 scope).
--
-- Rewrites three places that carry the legacy strings:
--   1. keryx_orders.exit_reason  — placement-site intent (Phase 3 column)
--   2. trade_exits.exit_reason   — fill-handler attribution
--   3. keryx_trades.exit_settings -> 'stop_loss' -> 'level' — JSONB used by
--      the SIM/backtest exit path in services/trading/_exit_orchestration.py
--
-- Greenfield rename per CLAUDE.md — no backwards-compat shims, no read-both
-- fallback. Apply atomically with the code rename.

SET search_path TO public;

BEGIN;

UPDATE keryx_orders
    SET exit_reason = 'tighten_on_tp'
    WHERE exit_reason = 'stop_on_tp';

UPDATE keryx_orders
    SET exit_reason = 'tighten_on_in_profit'
    WHERE exit_reason IN ('auto_tightened', 'tighter_stop');

UPDATE trade_exits
    SET exit_reason = 'tighten_on_tp'
    WHERE exit_reason = 'stop_on_tp';

UPDATE trade_exits
    SET exit_reason = 'tighten_on_in_profit'
    WHERE exit_reason IN ('auto_tightened', 'tighter_stop');

UPDATE keryx_trades
    SET exit_settings = jsonb_set(
        exit_settings,
        '{stop_loss,level}',
        '"tighten_on_tp"'::jsonb,
        false
    )
    WHERE exit_settings #>> '{stop_loss,level}' = 'stop_on_tp';

UPDATE keryx_trades
    SET exit_settings = jsonb_set(
        exit_settings,
        '{stop_loss,level}',
        '"tighten_on_in_profit"'::jsonb,
        false
    )
    WHERE exit_settings #>> '{stop_loss,level}' IN ('auto_tightened', 'tighter_stop');

COMMIT;
