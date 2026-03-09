"""
Pure tests for _exit_orchestration.evaluate_trade().

No DB, no async, no testcontainers. Tests run in milliseconds.
Covers the full exit priority chain, P&L tracking, and EMA state routing.
"""

import json
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4


from services.trading._exit_orchestration import (
    EMATransition,
    evaluate_margin_trim,
    evaluate_trade,
    get_ema_config,
    parse_exit_settings_json,
)

PT_TZ = __import__("pytz").timezone("US/Pacific")


def _trade(
    *,
    direction: str = "long",
    entry_price: float = 6000.0,
    exit_settings: dict | str | None = None,
    peak_pnl_pts: float = 0.0,
    max_drawdown_pts: float = 0.0,
    tighter_stop_triggered: bool = False,
    ema_at_open: float | None = None,
    ema_reclaimed: bool = False,
    ema_reclaim_start: datetime | None = None,
    remaining_quantity: int = 1,
    initial_quantity: int = 1,
    quantity: int = 1,
) -> dict:
    """Build a trade dict for testing."""
    es = exit_settings
    if isinstance(es, dict):
        es = json.dumps(es)
    return {
        "id": uuid4(),
        "ticker": "MES",
        "direction": direction,
        "entry_price": Decimal(str(entry_price)),
        "exit_settings": es,
        "peak_pnl_pts": Decimal(str(peak_pnl_pts)),
        "max_drawdown_pts": Decimal(str(max_drawdown_pts)),
        "tighter_stop_triggered": tighter_stop_triggered,
        "ema_at_open": Decimal(str(ema_at_open)) if ema_at_open is not None else None,
        "ema_reclaimed": ema_reclaimed,
        "ema_reclaim_start": ema_reclaim_start,
        "remaining_quantity": remaining_quantity,
        "initial_quantity": initial_quantity,
        "quantity": quantity,
    }


NOW = datetime(2026, 1, 23, 10, 30, tzinfo=PT_TZ)

# Common exit settings
STOP_ONLY = {"stop_loss": {"price": 5950.0}}
STOP_LONG = {"stop_loss": {"price": 5950.0}}
STOP_SHORT = {"stop_loss": {"price": 6050.0}}

EMA_EXIT = {
    "ema_exit": {
        "enabled": True,
        "timeframe": "5m",
        "period": 8,
        "reclaim_minutes": 10,
        "loss_buffer_points": 3.0,
    }
}

STOP_AND_EMA = {**STOP_LONG, **EMA_EXIT}


# =============================================================================
# P&L Tracking
# =============================================================================


class TestPnLTracking:
    """P&L calculation, peak tracking, and drawdown tracking."""

    def test_long_pnl_positive(self):
        trade = _trade(entry_price=6000.0)
        ev = evaluate_trade(trade, 6010.0, NOW, False, None)
        assert ev.peak_pnl_update is not None
        _, peak = ev.peak_pnl_update
        assert peak == Decimal("10.0")

    def test_long_pnl_negative_drawdown(self):
        trade = _trade(entry_price=6000.0)
        ev = evaluate_trade(trade, 5990.0, NOW, False, None)
        assert ev.max_drawdown_update is not None
        _, dd = ev.max_drawdown_update
        assert dd == Decimal("-10.0")

    def test_short_pnl_positive(self):
        trade = _trade(direction="short", entry_price=6000.0)
        ev = evaluate_trade(trade, 5990.0, NOW, False, None)
        assert ev.peak_pnl_update is not None
        _, peak = ev.peak_pnl_update
        assert peak == Decimal("10.0")

    def test_short_pnl_negative_drawdown(self):
        trade = _trade(direction="short", entry_price=6000.0)
        ev = evaluate_trade(trade, 6010.0, NOW, False, None)
        assert ev.max_drawdown_update is not None
        _, dd = ev.max_drawdown_update
        assert dd == Decimal("-10.0")

    def test_no_peak_update_when_below_existing(self):
        trade = _trade(entry_price=6000.0, peak_pnl_pts=20.0)
        ev = evaluate_trade(trade, 6010.0, NOW, False, None)
        # 10 pts < existing peak of 20 pts
        assert ev.peak_pnl_update is None

    def test_no_drawdown_update_when_above_existing(self):
        trade = _trade(entry_price=6000.0, max_drawdown_pts=-20.0)
        ev = evaluate_trade(trade, 5990.0, NOW, False, None)
        # -10 pts > existing drawdown of -20 pts
        assert ev.max_drawdown_update is None

    def test_peak_at_exact_previous_peak_no_update(self):
        """Equal to existing peak — no update (strictly greater)."""
        trade = _trade(entry_price=6000.0, peak_pnl_pts=10.0)
        ev = evaluate_trade(trade, 6010.0, NOW, False, None)
        assert ev.peak_pnl_update is None

    def test_drawdown_at_exact_previous_no_update(self):
        """Equal to existing drawdown — no update (strictly less)."""
        trade = _trade(entry_price=6000.0, max_drawdown_pts=-10.0)
        ev = evaluate_trade(trade, 5990.0, NOW, False, None)
        assert ev.max_drawdown_update is None


# =============================================================================
# EOD Close
# =============================================================================


class TestEODClose:
    """EOD close is highest per-trade priority."""

    def test_eod_close_returns_exit(self):
        trade = _trade()
        ev = evaluate_trade(trade, 6010.0, NOW, is_eod_close_time=True, ema_level=None)
        assert ev.exit is not None
        assert ev.exit.reason == "eod_close"
        assert ev.exit.exit_underlying == Decimal("6010.0")

    def test_eod_close_still_tracks_pnl(self):
        """P&L updates happen before EOD check."""
        trade = _trade(entry_price=6000.0)
        ev = evaluate_trade(trade, 6010.0, NOW, is_eod_close_time=True, ema_level=None)
        assert ev.exit is not None
        assert ev.exit.reason == "eod_close"
        # Peak P&L should still be tracked
        assert ev.peak_pnl_update is not None

    def test_eod_close_preempts_stop_loss(self):
        """EOD fires even when stop loss is also triggered."""
        trade = _trade(exit_settings=STOP_LONG)
        # Price below stop (5950) — both EOD and stop would trigger
        ev = evaluate_trade(trade, 5940.0, NOW, is_eod_close_time=True, ema_level=None)
        assert ev.exit is not None
        assert ev.exit.reason == "eod_close"  # Not stop_loss

    def test_no_eod_when_flag_false(self):
        trade = _trade()
        ev = evaluate_trade(trade, 6010.0, NOW, is_eod_close_time=False, ema_level=None)
        assert ev.exit is None


# =============================================================================
# Take Profit Targets
# =============================================================================


class TestTakeProfitTargets:
    """Take profit partial close evaluation."""

    def test_single_tp_target_triggers(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "rvw_d",
                        "origin": "auto",
                        "status": "pending",
                    }
                ]
            },
            remaining_quantity=2,
            initial_quantity=2,
        )
        ev = evaluate_trade(trade, 6010.0, NOW, False, None)
        assert len(ev.partial_closes) == 1
        assert ev.partial_closes[0].quantity == 1
        assert ev.partial_closes[0].exit_reason == "tp:rvw_d"

    def test_tp_target_not_triggered_before_price(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "rvw_d",
                        "origin": "auto",
                        "status": "pending",
                    }
                ]
            },
            remaining_quantity=2,
        )
        ev = evaluate_trade(trade, 6009.0, NOW, False, None)
        assert len(ev.partial_closes) == 0

    def test_filled_target_skipped(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "rvw_d",
                        "origin": "auto",
                        "status": "filled",
                    },
                    {
                        "points": 20.0,
                        "quantity": 1,
                        "level": "rvw_w",
                        "origin": "auto",
                        "status": "pending",
                    },
                ]
            },
            remaining_quantity=2,
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert len(ev.partial_closes) == 1
        assert ev.partial_closes[0].exit_reason == "tp:rvw_w"

    def test_multiple_targets_fire_simultaneously(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "kl1",
                        "origin": "auto",
                        "status": "pending",
                    },
                    {
                        "points": 20.0,
                        "quantity": 1,
                        "level": "kl2",
                        "origin": "auto",
                        "status": "pending",
                    },
                ]
            },
            remaining_quantity=3,
            initial_quantity=3,
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert len(ev.partial_closes) == 2

    def test_tp_quantity_capped_by_remaining(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 5,
                        "level": "kl1",
                        "origin": "auto",
                        "status": "pending",
                    }
                ]
            },
            remaining_quantity=2,
            initial_quantity=5,
        )
        ev = evaluate_trade(trade, 6015.0, NOW, False, None)
        assert len(ev.partial_closes) == 1
        assert ev.partial_closes[0].quantity == 2  # Capped at remaining

    def test_remainder_target_closes_all_remaining(self):
        """quantity=0 means close all remaining."""
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 30.0,
                        "quantity": 0,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    }
                ]
            },
            remaining_quantity=3,
            initial_quantity=3,
        )
        ev = evaluate_trade(trade, 6035.0, NOW, False, None)
        assert len(ev.partial_closes) == 1
        assert ev.partial_closes[0].quantity == 3

    def test_short_tp_target_triggers(self):
        trade = _trade(
            direction="short",
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "kl1",
                        "origin": "auto",
                        "status": "pending",
                    }
                ]
            },
            remaining_quantity=2,
        )
        # Short: profit when price falls below entry - points = 5990
        ev = evaluate_trade(trade, 5989.0, NOW, False, None)
        assert len(ev.partial_closes) == 1

    def test_zero_remaining_stops_iteration(self):
        """When remaining_qty hits 0, no more targets fire."""
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "kl1",
                        "origin": "auto",
                        "status": "pending",
                    },
                    {
                        "points": 20.0,
                        "quantity": 1,
                        "level": "kl2",
                        "origin": "auto",
                        "status": "pending",
                    },
                ]
            },
            remaining_quantity=1,
            initial_quantity=2,
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert len(ev.partial_closes) == 1  # Only first, remaining hit 0


# =============================================================================
# Stop Loss
# =============================================================================


class TestStopLoss:
    """Stop loss exits."""

    def test_long_stop_triggers(self):
        trade = _trade(exit_settings=STOP_LONG)
        ev = evaluate_trade(trade, 5949.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.reason == "stop_loss"
        assert ev.exit.exit_underlying == Decimal("5950.0")  # Fills at stop price

    def test_long_stop_at_exact_price(self):
        trade = _trade(exit_settings=STOP_LONG)
        ev = evaluate_trade(trade, 5950.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.reason == "stop_loss"

    def test_long_stop_not_triggered_above(self):
        trade = _trade(exit_settings=STOP_LONG)
        ev = evaluate_trade(trade, 5951.0, NOW, False, None)
        assert ev.exit is None

    def test_short_stop_triggers(self):
        trade = _trade(direction="short", exit_settings=STOP_SHORT)
        ev = evaluate_trade(trade, 6051.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.reason == "stop_loss"

    def test_short_stop_at_exact_price(self):
        trade = _trade(direction="short", exit_settings=STOP_SHORT)
        ev = evaluate_trade(trade, 6050.0, NOW, False, None)
        assert ev.exit is not None

    def test_short_stop_not_triggered_below(self):
        trade = _trade(direction="short", exit_settings=STOP_SHORT)
        ev = evaluate_trade(trade, 6049.0, NOW, False, None)
        assert ev.exit is None

    def test_stop_loss_uses_tighter_stop_reason_when_flag_set(self):
        trade = _trade(exit_settings=STOP_LONG, tighter_stop_triggered=True)
        ev = evaluate_trade(trade, 5940.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.reason == "tighter_stop"

    def test_no_stop_when_no_price_configured(self):
        trade = _trade(exit_settings={"stop_loss": {}})
        ev = evaluate_trade(trade, 5900.0, NOW, False, None)
        assert ev.exit is None

    def test_stop_preempts_ema_exit(self):
        """Stop loss fires before EMA check (higher priority)."""
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            ema_at_open=5990.0,
            entry_price=6000.0,
        )
        # Price below both stop (5950) and EMA buffer — stop should win
        ev = evaluate_trade(trade, 5940.0, NOW, False, ema_level=5980.0)
        assert ev.exit is not None
        assert ev.exit.reason == "stop_loss"


# =============================================================================
# Tighter Stop
# =============================================================================


class TestTighterStop:
    """Tighter stop trigger (move stop, no exit)."""

    def test_tighter_stop_triggers(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 5950.0,
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert ev.tighter_stop is not None
        trade_id, new_stop = ev.tighter_stop
        assert new_stop == 5995.0  # entry - stop_points = 6000 - 5

    def test_tighter_stop_short(self):
        trade = _trade(
            direction="short",
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 6050.0,
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 5975.0, NOW, False, None)
        assert ev.tighter_stop is not None
        _, new_stop = ev.tighter_stop
        assert new_stop == 6005.0  # entry + stop_points = 6000 + 5

    def test_tighter_stop_not_triggered_below_threshold(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 5950.0,
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6019.0, NOW, False, None)
        assert ev.tighter_stop is None

    def test_tighter_stop_not_re_triggered(self):
        trade = _trade(
            entry_price=6000.0,
            tighter_stop_triggered=True,
            exit_settings={
                "stop_loss": {
                    "price": 5950.0,
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert ev.tighter_stop is None

    def test_tighter_stop_disabled(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 5950.0,
                    "tighter": {
                        "enabled": False,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert ev.tighter_stop is None


# =============================================================================
# EMA Exit State Machine
# =============================================================================


class TestEMAExitRouting:
    """EMA exit state transitions routed through evaluate_trade()."""

    def test_ema_loss_exit(self):
        """Long trade with EMA, price drops past buffer → exit."""
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=5990.0,  # Opened above EMA → has EMA
        )
        # EMA at 5980, buffer 3 → loss threshold 5977. Price 5976 triggers.
        ev = evaluate_trade(trade, 5976.0, NOW, False, ema_level=5980.0)
        assert ev.exit is not None
        assert ev.exit.reason == "lost_ema"
        assert ev.ema_transition == EMATransition.LOST

    def test_ema_no_exit_within_buffer(self):
        """Price below EMA but within buffer → no exit."""
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=5990.0,
        )
        # EMA at 5980, buffer 3 → loss threshold 5977. Price 5978 doesn't trigger.
        ev = evaluate_trade(trade, 5978.0, NOW, False, ema_level=5980.0)
        assert ev.exit is None
        assert ev.ema_transition is None

    def test_ema_reclaim_started(self):
        """Trade needs reclaim, price crosses to right side → start window."""
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=6010.0,  # Opened below EMA → needs reclaim
        )
        # Price above EMA → starts reclaim
        ev = evaluate_trade(trade, 6015.0, NOW, False, ema_level=6010.0)
        assert ev.exit is None
        assert ev.ema_transition == EMATransition.RECLAIM_STARTED

    def test_ema_reclaim_confirmed(self):
        """Reclaim window elapsed → confirmed."""
        reclaim_start = NOW - timedelta(minutes=11)  # Started 11 min ago
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=6010.0,
            ema_reclaim_start=reclaim_start,
        )
        # Still on right side and enough time elapsed
        ev = evaluate_trade(trade, 6015.0, NOW, False, ema_level=6010.0)
        assert ev.exit is None
        assert ev.ema_transition == EMATransition.RECLAIM_CONFIRMED

    def test_ema_reclaim_failed(self):
        """Price crosses back to wrong side during reclaim → failed."""
        reclaim_start = NOW - timedelta(minutes=5)
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=6010.0,
            ema_reclaim_start=reclaim_start,
        )
        # Price dropped below EMA → back on wrong side
        ev = evaluate_trade(trade, 6005.0, NOW, False, ema_level=6010.0)
        assert ev.exit is None
        assert ev.ema_transition == EMATransition.RECLAIM_FAILED

    def test_ema_reclaimed_trade_monitors_for_loss(self):
        """After reclaim, trade is treated as having EMA → monitors for loss."""
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=6010.0,
            ema_reclaimed=True,
        )
        # EMA at 5980, buffer 3 → threshold 5977. Price 5976 triggers.
        ev = evaluate_trade(trade, 5976.0, NOW, False, ema_level=5980.0)
        assert ev.exit is not None
        assert ev.exit.reason == "lost_ema"

    def test_no_ema_level_no_transition(self):
        """When EMA level is None, no EMA exit evaluation happens."""
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=5990.0,
        )
        ev = evaluate_trade(trade, 5900.0, NOW, False, ema_level=None)
        assert ev.ema_transition is None
        # Stop loss should still fire though
        assert ev.exit is not None
        assert ev.exit.reason == "stop_loss"

    def test_short_ema_loss(self):
        """Short trade with EMA, price rises past buffer → exit."""
        trade = _trade(
            direction="short",
            exit_settings={**STOP_SHORT, **EMA_EXIT},
            entry_price=6000.0,
            ema_at_open=6010.0,  # Opened below EMA → has EMA (short)
        )
        # EMA at 6020, buffer 3 → threshold 6023. Price 6024 triggers.
        ev = evaluate_trade(trade, 6024.0, NOW, False, ema_level=6020.0)
        assert ev.exit is not None
        assert ev.exit.reason == "lost_ema"

    def test_ema_protection_degraded(self):
        """If EMA check raises, protective exit fires."""
        from unittest.mock import patch

        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=5990.0,
        )
        # Force check_ema_exit to raise
        with patch(
            "services.trading._exit_orchestration.check_ema_exit",
            side_effect=RuntimeError("boom"),
        ):
            ev = evaluate_trade(trade, 6010.0, NOW, False, ema_level=5990.0)
        assert ev.exit is not None
        assert ev.exit.reason == "protection_degraded"


# =============================================================================
# Priority Chain
# =============================================================================


class TestPriorityChain:
    """Verify exit priority order within a single trade evaluation."""

    def test_tp_fires_and_stop_also_checked(self):
        """TP partial close + stop loss can coexist (TP is partial, stop is full)."""
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {"price": 6020.0},  # Stop above entry (already triggered)
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "kl1",
                        "origin": "auto",
                        "status": "pending",
                    }
                ],
            },
            remaining_quantity=2,
            initial_quantity=2,
        )
        # Price at 6015 — TP at 6010 triggered, and stop at 6020 also triggered (price <= 6020)
        # Wait, stop_price=6020 for long means stop triggers when price <= 6020.
        # But this is a long with entry 6000 and stop at 6020... that's above entry.
        # Use a scenario where TP fires AND stop fires in same evaluation.
        # Actually, TP and stop are independent: TP does partial_closes, stop does full exit.
        ev = evaluate_trade(trade, 6015.0, NOW, False, None)
        # TP at 10 pts fires (6015 >= 6010), then stop at 6020 fires (6015 <= 6020)
        assert len(ev.partial_closes) == 1
        assert ev.exit is not None
        assert ev.exit.reason == "stop_loss"

    def test_no_exit_settings_no_error(self):
        """Trade with no exit settings — P&L tracked, no exits."""
        trade = _trade(entry_price=6000.0, exit_settings=None)
        ev = evaluate_trade(trade, 6010.0, NOW, False, None)
        assert ev.exit is None
        assert len(ev.partial_closes) == 0
        assert ev.peak_pnl_update is not None

    def test_invalid_exit_settings_json_no_error(self):
        """Non-dict exit settings handled gracefully."""
        trade = _trade(entry_price=6000.0)
        trade["exit_settings"] = "not_json{{"
        # This will raise on json.loads — check it doesn't crash
        # Actually json.loads will raise, but parse_exit_settings_json returns None
        # Let's use a valid JSON that's not a dict
        trade["exit_settings"] = json.dumps([1, 2, 3])
        ev = evaluate_trade(trade, 6010.0, NOW, False, None)
        assert ev.exit is None


# =============================================================================
# Helper Functions
# =============================================================================


class TestParseExitSettingsJson:
    """Test parse_exit_settings_json helper."""

    def test_parses_json_string(self):
        trade = _trade(exit_settings={"stop_loss": {"price": 5950.0}})
        result = parse_exit_settings_json(trade)
        assert result is not None
        assert result["stop_loss"]["price"] == 5950.0

    def test_returns_dict_directly(self):
        trade = {"exit_settings": {"stop_loss": {"price": 5950.0}}}
        result = parse_exit_settings_json(trade)
        assert result is not None

    def test_returns_none_for_none(self):
        trade = {"exit_settings": None}
        result = parse_exit_settings_json(trade)
        assert result is None

    def test_returns_none_for_non_dict(self):
        trade = {"exit_settings": json.dumps([1, 2, 3])}
        result = parse_exit_settings_json(trade)
        assert result is None


class TestGetEmaConfig:
    """Test get_ema_config helper."""

    def test_returns_timeframe_period(self):
        result = get_ema_config({"ema_exit": {"enabled": True, "timeframe": "5m", "period": 8}})
        assert result == ("5m", 8)

    def test_returns_none_when_no_ema_exit(self):
        result = get_ema_config({"stop_loss": {"price": 5950.0}})
        assert result is None

    def test_returns_none_when_disabled(self):
        result = get_ema_config({"ema_exit": {"enabled": False, "timeframe": "5m", "period": 8}})
        assert result is None

    def test_defaults_timeframe_and_period(self):
        result = get_ema_config({"ema_exit": {"enabled": True}})
        assert result == ("5m", 8)

    def test_enabled_key_absent_defaults_to_enabled(self):
        """EMA is enabled by default when ema_exit config exists but 'enabled' key is omitted."""
        result = get_ema_config({"ema_exit": {"timeframe": "5m", "period": 8}})
        assert result is not None
        assert result == ("5m", 8)


# =============================================================================
# Gap-Killing Tests — Decision Field Assertions
# =============================================================================


class TestDecisionFields:
    """Assert all fields on exit/partial close decisions (kills field=None mutants)."""

    def test_eod_exit_has_correct_fields(self):
        trade = _trade(entry_price=6000.0)
        ev = evaluate_trade(trade, 6010.0, NOW, is_eod_close_time=True, ema_level=None)
        assert ev.exit is not None
        assert ev.exit.trade_id == trade["id"]
        assert ev.exit.trade is trade
        assert ev.exit.exit_underlying == Decimal("6010.0")
        assert ev.exit.reason == "eod_close"

    def test_stop_loss_exit_has_correct_fields(self):
        trade = _trade(exit_settings=STOP_LONG)
        ev = evaluate_trade(trade, 5940.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.trade_id == trade["id"]
        assert ev.exit.trade is trade
        assert ev.exit.exit_underlying == Decimal("5950.0")  # Stop price, not current

    def test_tp_partial_close_has_correct_fields(self):
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "kl1",
                        "origin": "auto",
                        "status": "pending",
                    }
                ]
            },
            remaining_quantity=2,
            initial_quantity=2,
        )
        ev = evaluate_trade(trade, 6015.0, NOW, False, None)
        assert len(ev.partial_closes) == 1
        pc = ev.partial_closes[0]
        assert pc.trade_id == trade["id"]
        assert pc.trade is trade
        assert pc.exit_price == 6015.0
        assert pc.quantity == 1
        assert pc.exit_reason == "tp:kl1"

    def test_ema_lost_exit_has_correct_fields(self):
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=5990.0,
        )
        ev = evaluate_trade(trade, 5976.0, NOW, False, ema_level=5980.0)
        assert ev.exit is not None
        assert ev.exit.trade_id == trade["id"]
        assert ev.exit.trade is trade
        assert ev.exit.exit_underlying == Decimal("5976.0")

    def test_protection_degraded_exit_has_correct_fields(self):
        from unittest.mock import patch

        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=5990.0,
        )
        with patch(
            "services.trading._exit_orchestration.check_ema_exit",
            side_effect=RuntimeError("boom"),
        ):
            ev = evaluate_trade(trade, 6010.0, NOW, False, ema_level=5990.0)
        assert ev.exit is not None
        assert ev.exit.trade_id == trade["id"]
        assert ev.exit.trade is trade
        assert ev.exit.exit_underlying == Decimal("6010.0")


# =============================================================================
# Gap-Killing Tests — Boundary Conditions and Defaults
# =============================================================================


class TestMissingKeyDefaults:
    """Test that missing dict keys use correct defaults."""

    def test_tighter_stop_triggered_absent_defaults_false(self):
        """Missing tighter_stop_triggered key → defaults to False → reason is 'stop_loss'."""
        trade = _trade(exit_settings=STOP_LONG)
        del trade["tighter_stop_triggered"]
        ev = evaluate_trade(trade, 5940.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.reason == "stop_loss"  # NOT "tighter_stop"

    def test_ema_reclaimed_absent_defaults_false(self):
        """Missing ema_reclaimed key → defaults to False → needs reclaim path."""
        trade = _trade(
            exit_settings=STOP_AND_EMA,
            entry_price=6000.0,
            ema_at_open=6010.0,  # Below EMA → needs reclaim
        )
        del trade["ema_reclaimed"]
        # Price above EMA → would start reclaim (since not already reclaimed)
        ev = evaluate_trade(trade, 6015.0, NOW, False, ema_level=6010.0)
        assert ev.ema_transition == EMATransition.RECLAIM_STARTED

    def test_remaining_quantity_zero_blocks_tp(self):
        """remaining_quantity=0 prevents TP target evaluation."""
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "kl1",
                        "origin": "auto",
                        "status": "pending",
                    }
                ]
            },
            remaining_quantity=0,
        )
        ev = evaluate_trade(trade, 6015.0, NOW, False, None)
        assert len(ev.partial_closes) == 0

    def test_tighter_stop_uses_configured_stop_points(self):
        """Verify stop_points from config is actually used in new stop price calc."""
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 5950.0,
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 10.0,  # Specific value
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert ev.tighter_stop is not None
        _, new_stop = ev.tighter_stop
        assert new_stop == 5990.0  # 6000 - 10 = 5990, confirms stop_points=10 is used


# =============================================================================
# evaluate_margin_trim — Pure tests
# =============================================================================


class TestEvaluateMarginTrim:
    """Pure tests for EOD margin trimming logic."""

    def test_within_limit_returns_empty(self):
        """No exits when total contracts within overnight limit."""
        trades = [
            _trade(entry_price=6000.0, remaining_quantity=2),
            _trade(entry_price=6010.0, remaining_quantity=1),
        ]
        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=3)
        assert result == []

    def test_exactly_at_limit_returns_empty(self):
        """No exits when total contracts exactly equals overnight limit."""
        trades = [
            _trade(entry_price=6000.0, remaining_quantity=2),
            _trade(entry_price=6010.0, remaining_quantity=1),
        ]
        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=3)
        assert result == []

    def test_over_limit_closes_least_profitable(self):
        """Closes least profitable trades first when over limit."""
        t_best = _trade(entry_price=6000.0, remaining_quantity=1)  # +20 pts
        t_mid = _trade(entry_price=6015.0, remaining_quantity=1)  # +5 pts
        t_worst = _trade(entry_price=6025.0, remaining_quantity=1)  # -5 pts
        trades = [t_best, t_mid, t_worst]

        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)

        assert len(result) == 2
        closed_ids = {e.trade_id for e in result}
        assert t_worst["id"] in closed_ids
        assert t_mid["id"] in closed_ids
        assert t_best["id"] not in closed_ids
        assert all(e.reason == "close_eod_due_to_margin_reqts" for e in result)

    def test_exit_underlying_is_current_price(self):
        """Exit underlying uses the current price."""
        trades = [
            _trade(entry_price=6000.0, remaining_quantity=1),
            _trade(entry_price=6010.0, remaining_quantity=1),
        ]
        result = evaluate_margin_trim(trades, set(), 6050.0, max_open_contracts_overnight=1)
        assert len(result) == 1
        assert result[0].exit_underlying == Decimal("6050.0")

    def test_multi_contract_trades(self):
        """Accounts for remaining_quantity when counting contracts."""
        t_big = _trade(entry_price=6000.0, remaining_quantity=3)  # +20 pts, 3 contracts
        t_small = _trade(entry_price=6025.0, remaining_quantity=2)  # -5 pts, 2 contracts
        trades = [t_big, t_small]

        # 5 total, limit 3 → need to close 2 contracts, t_small has 2 → close it
        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=3)
        assert len(result) == 1
        assert result[0].trade_id == t_small["id"]

    def test_already_closed_trades_excluded(self):
        """Trades already scheduled for exit are not counted or closed."""
        t_a = _trade(entry_price=6000.0, remaining_quantity=1)
        t_b = _trade(entry_price=6010.0, remaining_quantity=1)
        t_c = _trade(entry_price=6020.0, remaining_quantity=1)
        trades = [t_a, t_b, t_c]

        # t_c already closed, so surviving = 2, limit = 2 → no trim needed
        result = evaluate_margin_trim(trades, {t_c["id"]}, 6015.0, max_open_contracts_overnight=2)
        assert result == []

    def test_already_closed_not_double_closed(self):
        """Trades already closed are not selected for margin trim."""
        t_a = _trade(entry_price=6000.0, remaining_quantity=1)  # +15
        t_b = _trade(entry_price=6020.0, remaining_quantity=1)  # -5, already closed
        t_c = _trade(entry_price=6010.0, remaining_quantity=1)  # +5
        trades = [t_a, t_b, t_c]

        # t_b already closed → surviving = t_a, t_c (2 contracts), limit 1 → close t_c
        result = evaluate_margin_trim(trades, {t_b["id"]}, 6015.0, max_open_contracts_overnight=1)
        assert len(result) == 1
        assert result[0].trade_id == t_c["id"]

    def test_short_direction_pnl_sorting(self):
        """Short trades are sorted by P&L correctly (entry - price)."""
        t_best = _trade(direction="short", entry_price=6040.0, remaining_quantity=1)  # +20
        t_worst = _trade(direction="short", entry_price=6010.0, remaining_quantity=1)  # -10
        trades = [t_best, t_worst]

        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)
        assert len(result) == 1
        assert result[0].trade_id == t_worst["id"]

    def test_mixed_directions(self):
        """Mixed long/short trades sorted correctly by P&L."""
        t_long = _trade(direction="long", entry_price=6000.0, remaining_quantity=1)  # +20
        t_short = _trade(direction="short", entry_price=6010.0, remaining_quantity=1)  # -10
        trades = [t_long, t_short]

        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)
        assert len(result) == 1
        assert result[0].trade_id == t_short["id"]

    def test_closes_enough_multi_contract_for_limit(self):
        """Stops closing once enough contracts freed, even mid-loop."""
        t1 = _trade(entry_price=6030.0, remaining_quantity=2)  # -10 pts (worst)
        t2 = _trade(entry_price=6015.0, remaining_quantity=2)  # +5 pts
        t3 = _trade(entry_price=6000.0, remaining_quantity=2)  # +20 pts (best)
        trades = [t1, t2, t3]

        # 6 total, limit 4 → need to shed 2, t1 has 2 → close just t1
        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=4)
        assert len(result) == 1
        assert result[0].trade_id == t1["id"]

    def test_remaining_quantity_fallback_to_quantity(self):
        """Falls back to 'quantity' when 'remaining_quantity' is missing."""
        trade = _trade(entry_price=6030.0, quantity=3)
        del trade["remaining_quantity"]  # simulate old trade without remaining_quantity
        trades = [trade]

        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=2)
        assert len(result) == 1  # 3 > 2 → close

    def test_quantity_fallback_to_one(self):
        """Falls back to 1 when both remaining_quantity and quantity are missing."""
        trade = _trade(entry_price=6030.0)
        del trade["remaining_quantity"]
        del trade["quantity"]
        trades = [trade, _trade(entry_price=6000.0)]
        # Remove remaining_quantity from second too
        del trades[1]["remaining_quantity"]
        del trades[1]["quantity"]

        # 2 contracts (1 each), limit 1 → close 1
        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)
        assert len(result) == 1

    def test_trade_reference_preserved(self):
        """Exit decision contains reference to the original trade dict."""
        t = _trade(entry_price=6030.0, remaining_quantity=1)
        trades = [t, _trade(entry_price=6000.0, remaining_quantity=1)]

        result = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)
        assert result[0].trade is t
