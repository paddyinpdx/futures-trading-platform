"""
Pure tests for _exit_orchestration.evaluate_trade().

No DB, no async, no testcontainers. Tests run in milliseconds.
Covers the full exit priority chain and P&L tracking.
"""

import json
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4


from services.trading._exit_orchestration import (
    evaluate_margin_trim,
    evaluate_trade,
    parse_exit_settings_json,
)

PT_TZ = __import__("pytz").timezone("US/Pacific")


def _trade(
    *,
    ticker: str = "MES",
    direction: str = "long",
    entry_price: float = 6000.0,
    exit_settings: dict | str | None = None,
    peak_pnl_pts: float = 0.0,
    max_drawdown_pts: float = 0.0,
    tighter_stop_triggered: bool = False,
    remaining_quantity: int = 1,
    initial_quantity: int = 1,
    quantity: int = 1,
    backtest_run_id: UUID | None = None,
    opened_at: datetime | None = None,
) -> dict:
    """Build a trade dict for testing.

    Defaults to ``backtest_run_id`` set — these unit tests exercise the
    pure ``evaluate_trade`` logic, which for the TP-check path is
    Keryx-side bookkeeping that only fires in backtest replay (live
    trades let IBKR's bracket TP child handle it). Tests that want to
    represent a live trade can pass ``backtest_run_id=None`` explicitly.
    """
    es = exit_settings
    if isinstance(es, dict):
        es = json.dumps(es)
    return {
        "id": uuid4(),
        "ticker": ticker,
        "direction": direction,
        "entry_price": Decimal(str(entry_price)),
        "exit_settings": es,
        "peak_pnl_pts": Decimal(str(peak_pnl_pts)),
        "max_drawdown_pts": Decimal(str(max_drawdown_pts)),
        "tighter_stop_triggered": tighter_stop_triggered,
        "remaining_quantity": remaining_quantity,
        "initial_quantity": initial_quantity,
        "quantity": quantity,
        "backtest_run_id": backtest_run_id if backtest_run_id is not None else uuid4(),
        "opened_at": opened_at,
    }


NOW = datetime(2026, 1, 23, 10, 30, tzinfo=PT_TZ)

# Common exit settings
STOP_ONLY = {"stop_loss": {"price": 5950.0}}
STOP_LONG = {"stop_loss": {"price": 5950.0}}
STOP_SHORT = {"stop_loss": {"price": 6050.0}}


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
# Pre-ON Forced Flat
# =============================================================================


class TestPreOnFlat:
    """Pre-ON forced flat is highest per-trade priority."""

    def test_pre_on_flat_returns_exit(self):
        trade = _trade()
        ev = evaluate_trade(trade, 6010.0, NOW, is_pre_on_flat_time=True, ema_level=None)
        assert ev.exit is not None
        assert ev.exit.reason == "pre_on_flat"
        assert ev.exit.exit_underlying == Decimal("6010.0")

    def test_pre_on_flat_still_tracks_pnl(self):
        """P&L updates happen before the flat check."""
        trade = _trade(entry_price=6000.0)
        ev = evaluate_trade(trade, 6010.0, NOW, is_pre_on_flat_time=True, ema_level=None)
        assert ev.exit is not None
        assert ev.exit.reason == "pre_on_flat"
        assert ev.peak_pnl_update is not None

    def test_pre_on_flat_preempts_stop_loss(self):
        """Flat fires even when stop loss is also triggered."""
        trade = _trade(exit_settings=STOP_LONG)
        ev = evaluate_trade(trade, 5940.0, NOW, is_pre_on_flat_time=True, ema_level=None)
        assert ev.exit is not None
        assert ev.exit.reason == "pre_on_flat"

    def test_no_flat_when_flag_false(self):
        trade = _trade()
        ev = evaluate_trade(trade, 6010.0, NOW, is_pre_on_flat_time=False, ema_level=None)
        assert ev.exit is None

    def test_friday_flat_tags_distinct_reason(self):
        """When the flat trigger is Friday weekend-flat, the exit is tagged
        friday_flat rather than pre_on_flat so analysis can tell the two apart."""
        trade = _trade()
        ev = evaluate_trade(
            trade,
            6010.0,
            NOW,
            is_pre_on_flat_time=True,
            ema_level=None,
            is_friday_close=True,
        )
        assert ev.exit is not None
        assert ev.exit.reason == "friday_flat"

    def test_pre_on_flat_default_when_friday_flag_false(self):
        """is_friday_close defaults to False → exit reason is pre_on_flat."""
        trade = _trade()
        ev = evaluate_trade(
            trade,
            6010.0,
            NOW,
            is_pre_on_flat_time=True,
            ema_level=None,
            is_friday_close=False,
        )
        assert ev.exit is not None
        assert ev.exit.reason == "pre_on_flat"


# =============================================================================
# Pre-ON Best-Effort BE Move
# =============================================================================


class TestPreOnBEWindow:
    """During 13:00–14:15 PT, in-profit trades get stop bumped to entry."""

    def test_be_move_fires_for_mes_long_at_buffer(self):
        """MES buffer is 5 pts; +5 is exactly the threshold and should trigger."""
        trade = _trade(ticker="MES", entry_price=6000.0, exit_settings=STOP_LONG)
        ev = evaluate_trade(
            trade,
            6005.0,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=True,
        )
        assert ev.tighter_stop is not None
        tid, new_stop, level = ev.tighter_stop
        assert tid == trade["id"]
        assert new_stop == 6000.0
        assert level == "pre_on_be"
        assert ev.exit is None  # BE move does not close the trade

    def test_be_move_does_not_fire_below_mes_buffer(self):
        trade = _trade(ticker="MES", entry_price=6000.0, exit_settings=STOP_LONG)
        ev = evaluate_trade(
            trade,
            6004.99,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=True,
        )
        assert ev.tighter_stop is None

    def test_be_move_uses_mnq_buffer_of_twelve_and_a_half(self):
        """MNQ scales 2.5x — buffer is 12.5 pts."""
        trade = _trade(
            ticker="MNQ",
            entry_price=22_000.0,
            exit_settings={"stop_loss": {"price": 21_950.0, "initial": 50.0}},
        )
        ev_below = evaluate_trade(
            trade,
            22_012.0,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=True,
        )
        assert ev_below.tighter_stop is None

        ev_at = evaluate_trade(
            trade,
            22_012.5,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=True,
        )
        assert ev_at.tighter_stop is not None
        assert ev_at.tighter_stop[1] == 22_000.0

    def test_be_move_does_not_loosen_already_tighter_stop(self):
        """If stop is already at/above entry, leave it alone."""
        trade = _trade(
            ticker="MES",
            entry_price=6000.0,
            exit_settings={"stop_loss": {"price": 6005.0, "initial": -5.0}},
        )
        ev = evaluate_trade(
            trade,
            6010.0,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=True,
        )
        assert ev.tighter_stop is None

    def test_be_move_handles_missing_stop(self):
        """Trade with no resolved stop price still gets BE move."""
        trade = _trade(ticker="MES", entry_price=6000.0, exit_settings=None)
        ev = evaluate_trade(
            trade,
            6010.0,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=True,
        )
        assert ev.tighter_stop is not None
        assert ev.tighter_stop[1] == 6000.0

    def test_be_move_short_direction(self):
        """Short trade in profit below entry should get stop pulled down to entry."""
        trade = _trade(
            ticker="MES",
            entry_price=6000.0,
            direction="short",
            exit_settings={"stop_loss": {"price": 6050.0, "initial": 50.0}},
        )
        ev = evaluate_trade(
            trade,
            5995.0,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=True,
        )
        assert ev.tighter_stop is not None
        assert ev.tighter_stop[1] == 6000.0

    def test_be_move_does_not_fire_when_flag_false(self):
        trade = _trade(ticker="MES", entry_price=6000.0, exit_settings=STOP_LONG)
        ev = evaluate_trade(
            trade,
            6010.0,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=False,
        )
        assert ev.tighter_stop is None

    def test_be_move_yields_to_forced_flat(self):
        """At 14:15 PT we're flat, not BE-moving — flat wins."""
        trade = _trade(ticker="MES", entry_price=6000.0, exit_settings=STOP_LONG)
        ev = evaluate_trade(
            trade,
            6010.0,
            NOW,
            is_pre_on_flat_time=True,
            is_pre_on_be_window=True,  # window is still open in time, but flat wins
        )
        assert ev.exit is not None
        assert ev.exit.reason == "pre_on_flat"

    def test_unknown_ticker_does_not_crash(self):
        trade = _trade(ticker="SPX", entry_price=6000.0, exit_settings=STOP_LONG)
        ev = evaluate_trade(
            trade,
            6100.0,
            NOW,
            is_pre_on_flat_time=False,
            is_pre_on_be_window=True,
        )
        # No buffer defined → no BE move, but also no exception.
        assert ev.tighter_stop is None


# =============================================================================
# Stale Trade BE
# =============================================================================


def _stale_be_settings(
    *,
    stop_price: float = 5950.0,
    minutes: float = 5.0,
    min_profit_points: float = 30.0,
) -> dict:
    """Exit settings with time_based.stale_trade_be enabled (session='both')."""
    return {
        "stop_loss": {"price": stop_price},
        "time_based": {
            "enabled": True,
            "stale_trade_be": {
                "enabled": True,
                "minutes": minutes,
                "min_profit_points": min_profit_points,
                "session": "both",
            },
        },
    }


class TestStaleTradeBE:
    """Move stop to BE when a trade has stalled — but only when doing so
    won't fire the new stop on the next tick (i.e. the trade is currently
    in profit). Regression for the 2026-05-27 prod incident where a stale
    trade currently underwater was force-closed by the BE move.
    """

    def test_be_move_fires_when_stale_and_in_profit_long(self):
        opened = NOW.replace(hour=9, minute=0)  # 90 min before NOW (10:30)
        trade = _trade(
            entry_price=6000.0,
            exit_settings=_stale_be_settings(),
            peak_pnl_pts=5.0,
            opened_at=opened,
        )
        ev = evaluate_trade(trade, 6003.0, NOW, is_pre_on_flat_time=False)
        assert ev.tighter_stop is not None
        tid, new_stop, level = ev.tighter_stop
        assert tid == trade["id"]
        assert new_stop == 6000.0
        assert level == "stale_trade_be"

    def test_be_move_skipped_when_stale_but_currently_adverse_long(self):
        """The fix: a deeply-underwater trade past the stale window must NOT
        get its stop yanked up to entry — that would close it at market."""
        opened = NOW.replace(hour=9, minute=0)
        trade = _trade(
            entry_price=6000.0,
            exit_settings=_stale_be_settings(),
            peak_pnl_pts=2.0,
            opened_at=opened,
        )
        ev = evaluate_trade(trade, 5985.0, NOW, is_pre_on_flat_time=False)
        assert ev.tighter_stop is None

    def test_be_move_skipped_at_breakeven_long(self):
        """current_price == entry: pnl_points is not > 0, skip."""
        opened = NOW.replace(hour=9, minute=0)
        trade = _trade(
            entry_price=6000.0,
            exit_settings=_stale_be_settings(),
            peak_pnl_pts=2.0,
            opened_at=opened,
        )
        ev = evaluate_trade(trade, 6000.0, NOW, is_pre_on_flat_time=False)
        assert ev.tighter_stop is None

    def test_be_move_skipped_before_stale_window(self):
        opened = NOW.replace(hour=10, minute=28)  # 2 min before NOW, < 5 min
        trade = _trade(
            entry_price=6000.0,
            exit_settings=_stale_be_settings(),
            peak_pnl_pts=2.0,
            opened_at=opened,
        )
        ev = evaluate_trade(trade, 6003.0, NOW, is_pre_on_flat_time=False)
        assert ev.tighter_stop is None

    def test_be_move_skipped_when_peak_above_threshold(self):
        opened = NOW.replace(hour=9, minute=0)
        trade = _trade(
            entry_price=6000.0,
            exit_settings=_stale_be_settings(min_profit_points=30.0),
            peak_pnl_pts=35.0,
            opened_at=opened,
        )
        ev = evaluate_trade(trade, 6003.0, NOW, is_pre_on_flat_time=False)
        assert ev.tighter_stop is None

    def test_be_move_fires_when_stale_and_in_profit_short(self):
        opened = NOW.replace(hour=9, minute=0)
        trade = _trade(
            direction="short",
            entry_price=6000.0,
            exit_settings=_stale_be_settings(stop_price=6050.0),
            peak_pnl_pts=5.0,
            opened_at=opened,
        )
        ev = evaluate_trade(trade, 5997.0, NOW, is_pre_on_flat_time=False)
        assert ev.tighter_stop is not None
        assert ev.tighter_stop[1] == 6000.0
        assert ev.tighter_stop[2] == "stale_trade_be"

    def test_be_move_skipped_when_stale_but_currently_adverse_short(self):
        opened = NOW.replace(hour=9, minute=0)
        trade = _trade(
            direction="short",
            entry_price=6000.0,
            exit_settings=_stale_be_settings(stop_price=6050.0),
            peak_pnl_pts=2.0,
            opened_at=opened,
        )
        ev = evaluate_trade(trade, 6015.0, NOW, is_pre_on_flat_time=False)
        assert ev.tighter_stop is None

    def test_be_move_skipped_when_current_stop_already_at_or_past_entry(self):
        """Don't loosen a stop that's already at or beyond BE."""
        opened = NOW.replace(hour=9, minute=0)
        trade = _trade(
            entry_price=6000.0,
            exit_settings=_stale_be_settings(stop_price=6005.0),
            peak_pnl_pts=5.0,
            opened_at=opened,
        )
        ev = evaluate_trade(trade, 6003.0, NOW, is_pre_on_flat_time=False)
        assert ev.tighter_stop is None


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
        assert ev.exit.exit_underlying == Decimal("5949.0")  # Fills at worse of stop/current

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
        assert ev.exit.reason == "tighten_on_in_profit"

    def test_no_stop_when_no_price_configured(self):
        trade = _trade(exit_settings={"stop_loss": {}})
        ev = evaluate_trade(trade, 5900.0, NOW, False, None)
        assert ev.exit is None

    def test_stop_exit_records_sample_price(self):
        """Exit decision stores the sampled price for BT fill-realism auditing."""
        trade = _trade(exit_settings=STOP_LONG)
        ev = evaluate_trade(trade, 5949.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.sample_price == 5949.0

    def test_short_stop_clean_cross_fills_at_stop_price(self):
        """Short with prev_price below stop & current past → fill at stop_price.

        Reproduces trade 77d6b8ed: 5-sec BT downsample gapped past the stop;
        realistic fill is at stop_price, not the mid-gap sample.
        """
        trade = _trade(
            direction="short",
            entry_price=26608.25,
            exit_settings={"stop_loss": {"price": 26668.25}},
        )
        ev = evaluate_trade(
            trade,
            current_price=26738.25,
            current_time=NOW,
            is_pre_on_flat_time=False,
            ema_level=None,
            prev_price=26636.25,
        )
        assert ev.exit is not None
        assert ev.exit.reason == "stop_loss"
        assert ev.exit.exit_underlying == Decimal("26668.25")
        assert ev.exit.sample_price == 26738.25

    def test_short_stop_already_past_fills_at_current(self):
        """Short with prev already above stop → stop was behind market."""
        trade = _trade(direction="short", exit_settings=STOP_SHORT)
        ev = evaluate_trade(
            trade,
            current_price=6060.0,
            current_time=NOW,
            is_pre_on_flat_time=False,
            ema_level=None,
            prev_price=6055.0,  # Already above stop of 6050 from previous tick
        )
        assert ev.exit is not None
        assert ev.exit.exit_underlying == Decimal("6060.0")

    def test_long_stop_clean_cross_fills_at_stop_price(self):
        """Long with prev above stop & current gapped below → fill at stop_price."""
        trade = _trade(exit_settings=STOP_LONG)
        ev = evaluate_trade(
            trade,
            current_price=5900.0,
            current_time=NOW,
            is_pre_on_flat_time=False,
            ema_level=None,
            prev_price=5955.0,
        )
        assert ev.exit is not None
        assert ev.exit.exit_underlying == Decimal("5950.0")
        assert ev.exit.sample_price == 5900.0

    def test_no_prev_price_uses_pessimistic_fill(self):
        """Without prev_price, fall back to old pessimistic behavior."""
        trade = _trade(direction="short", exit_settings=STOP_SHORT)
        ev = evaluate_trade(trade, 6070.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.exit_underlying == Decimal("6070.0")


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
        trade_id, new_stop, level = ev.tighter_stop
        # Signed convention: +5 = stop in profit. Long profit side is above entry.
        assert new_stop == 6005.0  # entry + stop_points = 6000 + 5
        assert level == "tighten_on_in_profit"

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
        _, new_stop, level = ev.tighter_stop
        # Signed convention: +5 = stop in profit. Short profit side is below entry.
        assert new_stop == 5995.0  # entry - stop_points = 6000 - 5
        assert level == "tighten_on_in_profit"

    def test_tighter_stop_negative_is_loss_side_long(self):
        # -40 = stop still in loss (the validated FVGREV config): 40 below entry.
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 5870.0,  # initial -130
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 50.0,
                        "stop_points": -40.0,
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6055.0, NOW, False, None)
        assert ev.tighter_stop is not None
        _, new_stop, _ = ev.tighter_stop
        assert new_stop == 5960.0  # entry + (-40) = 6000 - 40, still below entry

    def test_tighter_stop_negative_is_loss_side_short(self):
        trade = _trade(
            direction="short",
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 6130.0,  # initial -130
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 50.0,
                        "stop_points": -40.0,
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 5945.0, NOW, False, None)
        assert ev.tighter_stop is not None
        _, new_stop, _ = ev.tighter_stop
        assert new_stop == 6040.0  # entry - (-40) = 6000 + 40, still above entry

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

    def test_long_skipped_when_existing_stop_already_tighter(self):
        """Manual stop above tighter-stop level → don't worsen the stop."""
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 6010.0,  # Manual stop already in more profit than tighter
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,  # +5 profit → would set stop to 6005
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert ev.tighter_stop is None
        assert ev.tighter_stop_skip is not None
        assert ev.tighter_stop_skip[0] == trade["id"]

    def test_short_skipped_when_existing_stop_already_tighter(self):
        """Short: manual stop below tighter-stop level → don't worsen."""
        trade = _trade(
            direction="short",
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 5990.0,  # Manual stop already in more profit than tighter
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,  # +5 profit → would set stop to 5995 (short)
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 5975.0, NOW, False, None)
        assert ev.tighter_stop is None
        assert ev.tighter_stop_skip is not None

    def test_long_applied_when_existing_stop_is_worse(self):
        """Normal case: existing stop is further away → tighter stop applies."""
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 5950.0,  # 50 pts away
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,  # +5 profit → 6005, better than 5950
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert ev.tighter_stop is not None
        _, new_stop, _ = ev.tighter_stop
        assert new_stop == 6005.0
        assert ev.tighter_stop_skip is None

    def test_long_exact_equal_stop_not_applied(self):
        """Stop already at exact tighter-stop level → no-op (skip)."""
        trade = _trade(
            entry_price=6000.0,
            exit_settings={
                "stop_loss": {
                    "price": 6005.0,  # Exactly where tighter would set it (+5 profit)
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
        assert ev.tighter_stop_skip is not None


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
        ev = evaluate_trade(trade, 6015.0, NOW, False, None)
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


# =============================================================================
# Gap-Killing Tests — Decision Field Assertions
# =============================================================================


class TestDecisionFields:
    """Assert all fields on exit/partial close decisions (kills field=None mutants)."""

    def test_pre_on_flat_exit_has_correct_fields(self):
        trade = _trade(entry_price=6000.0)
        ev = evaluate_trade(trade, 6010.0, NOW, is_pre_on_flat_time=True, ema_level=None)
        assert ev.exit is not None
        assert ev.exit.trade_id == trade["id"]
        assert ev.exit.trade is trade
        assert ev.exit.exit_underlying == Decimal("6010.0")
        assert ev.exit.reason == "pre_on_flat"

    def test_stop_loss_exit_has_correct_fields(self):
        trade = _trade(exit_settings=STOP_LONG)
        ev = evaluate_trade(trade, 5940.0, NOW, False, None)
        assert ev.exit is not None
        assert ev.exit.trade_id == trade["id"]
        assert ev.exit.trade is trade
        assert ev.exit.exit_underlying == Decimal("5940.0")  # current price (worse than stop)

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
        assert ev.exit.reason == "stop_loss"  # NOT "tighten_on_in_profit"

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
                        "stop_points": 10.0,  # Specific value (+10 profit)
                    },
                }
            },
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)
        assert ev.tighter_stop is not None
        _, new_stop, _ = ev.tighter_stop
        assert new_stop == 6010.0  # 6000 + 10 = 6010, confirms stop_points=10 is used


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
        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=3)
        assert full == []
        assert partial == []

    def test_exactly_at_limit_returns_empty(self):
        """No exits when total contracts exactly equals overnight limit."""
        trades = [
            _trade(entry_price=6000.0, remaining_quantity=2),
            _trade(entry_price=6010.0, remaining_quantity=1),
        ]
        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=3)
        assert full == []
        assert partial == []

    def test_over_limit_closes_least_profitable(self):
        """Closes least profitable trades first when over limit."""
        t_best = _trade(entry_price=6000.0, remaining_quantity=1)  # +20 pts
        t_mid = _trade(entry_price=6015.0, remaining_quantity=1)  # +5 pts
        t_worst = _trade(entry_price=6025.0, remaining_quantity=1)  # -5 pts
        trades = [t_best, t_mid, t_worst]

        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)

        assert len(full) == 2
        assert partial == []
        closed_ids = {e.trade_id for e in full}
        assert t_worst["id"] in closed_ids
        assert t_mid["id"] in closed_ids
        assert t_best["id"] not in closed_ids
        assert all(e.reason == "close_eod_due_to_margin_reqts" for e in full)

    def test_exit_underlying_is_current_price(self):
        """Exit underlying uses the current price."""
        trades = [
            _trade(entry_price=6000.0, remaining_quantity=1),
            _trade(entry_price=6010.0, remaining_quantity=1),
        ]
        full, partial = evaluate_margin_trim(trades, set(), 6050.0, max_open_contracts_overnight=1)
        assert len(full) == 1
        assert partial == []
        assert full[0].exit_underlying == Decimal("6050.0")

    def test_multi_contract_trades(self):
        """Accounts for remaining_quantity when counting contracts."""
        t_big = _trade(entry_price=6000.0, remaining_quantity=3)  # +20 pts, 3 contracts
        t_small = _trade(entry_price=6025.0, remaining_quantity=2)  # -5 pts, 2 contracts
        trades = [t_big, t_small]

        # 5 total, limit 3 → need to close 2 contracts, t_small has 2 → close it
        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=3)
        assert len(full) == 1
        assert partial == []
        assert full[0].trade_id == t_small["id"]

    def test_already_closed_trades_excluded(self):
        """Trades already scheduled for exit are not counted or closed."""
        t_a = _trade(entry_price=6000.0, remaining_quantity=1)
        t_b = _trade(entry_price=6010.0, remaining_quantity=1)
        t_c = _trade(entry_price=6020.0, remaining_quantity=1)
        trades = [t_a, t_b, t_c]

        # t_c already closed, so surviving = 2, limit = 2 → no trim needed
        full, partial = evaluate_margin_trim(
            trades, {t_c["id"]}, 6015.0, max_open_contracts_overnight=2
        )
        assert full == []
        assert partial == []

    def test_already_closed_not_double_closed(self):
        """Trades already closed are not selected for margin trim."""
        t_a = _trade(entry_price=6000.0, remaining_quantity=1)  # +15
        t_b = _trade(entry_price=6020.0, remaining_quantity=1)  # -5, already closed
        t_c = _trade(entry_price=6010.0, remaining_quantity=1)  # +5
        trades = [t_a, t_b, t_c]

        # t_b already closed → surviving = t_a, t_c (2 contracts), limit 1 → close t_c
        full, partial = evaluate_margin_trim(
            trades, {t_b["id"]}, 6015.0, max_open_contracts_overnight=1
        )
        assert len(full) == 1
        assert partial == []
        assert full[0].trade_id == t_c["id"]

    def test_short_direction_pnl_sorting(self):
        """Short trades are sorted by P&L correctly (entry - price)."""
        t_best = _trade(direction="short", entry_price=6040.0, remaining_quantity=1)  # +20
        t_worst = _trade(direction="short", entry_price=6010.0, remaining_quantity=1)  # -10
        trades = [t_best, t_worst]

        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)
        assert len(full) == 1
        assert partial == []
        assert full[0].trade_id == t_worst["id"]

    def test_mixed_directions(self):
        """Mixed long/short trades sorted correctly by P&L."""
        t_long = _trade(direction="long", entry_price=6000.0, remaining_quantity=1)  # +20
        t_short = _trade(direction="short", entry_price=6010.0, remaining_quantity=1)  # -10
        trades = [t_long, t_short]

        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)
        assert len(full) == 1
        assert partial == []
        assert full[0].trade_id == t_short["id"]

    def test_closes_enough_multi_contract_for_limit(self):
        """Stops closing once enough contracts freed, even mid-loop."""
        t1 = _trade(entry_price=6030.0, remaining_quantity=2)  # -10 pts (worst)
        t2 = _trade(entry_price=6015.0, remaining_quantity=2)  # +5 pts
        t3 = _trade(entry_price=6000.0, remaining_quantity=2)  # +20 pts (best)
        trades = [t1, t2, t3]

        # 6 total, limit 4 → need to shed 2, t1 has 2 → close just t1
        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=4)
        assert len(full) == 1
        assert partial == []
        assert full[0].trade_id == t1["id"]

    def test_remaining_quantity_fallback_to_initial_quantity(self):
        """Falls back to 'initial_quantity' when 'remaining_quantity' is missing.

        Post-migration 145: trades.quantity is dropped. The fallback target
        is initial_quantity (the immutable original).
        """
        trade = _trade(entry_price=6030.0, initial_quantity=3, remaining_quantity=3)
        del trade["remaining_quantity"]  # simulate row read where col was NULL
        trades = [trade]

        # 3 contracts, limit 2 → partial-close 1 (single trade, can't full-close)
        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=2)
        assert full == []
        assert len(partial) == 1
        assert partial[0].quantity == 1

    def test_quantity_fallback_to_one(self):
        """Falls back to 1 when both remaining_quantity and initial_quantity are missing."""
        trade = _trade(entry_price=6030.0)
        del trade["remaining_quantity"]
        del trade["initial_quantity"]
        trades = [trade, _trade(entry_price=6000.0)]
        # Remove remaining_quantity from second too
        del trades[1]["remaining_quantity"]
        del trades[1]["initial_quantity"]

        # 2 contracts (1 each), limit 1 → close 1
        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)
        assert len(full) == 1
        assert partial == []

    def test_trade_reference_preserved(self):
        """Exit decision contains reference to the original trade dict."""
        t = _trade(entry_price=6030.0, remaining_quantity=1)
        trades = [t, _trade(entry_price=6000.0, remaining_quantity=1)]

        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=1)
        assert full[0].trade is t

    def test_single_trade_over_limit_partial_closes_excess(self):
        """Single trade with qty > limit is partial-closed for the excess."""
        # Reproduces the production bug: 1 trade with 4 contracts, ON limit 3.
        # Old behavior closed all 4; new behavior partial-closes 1.
        t = _trade(entry_price=6000.0, remaining_quantity=4)
        full, partial = evaluate_margin_trim([t], set(), 6020.0, max_open_contracts_overnight=3)
        assert full == []
        assert len(partial) == 1
        assert partial[0].trade_id == t["id"]
        assert partial[0].quantity == 1
        assert partial[0].exit_price == 6020.0
        assert partial[0].exit_reason == "close_eod_due_to_margin_reqts"

    def test_marginal_trim_after_full_closes(self):
        """Closes whole worst trades, then partial-closes the marginal next one."""
        # 3 trades × 2 contracts = 6, limit 3 → shed 3.
        # Worst (t_worst, 2) full-closes → excess 1.
        # Next worst (t_mid, 2) partial-closes 1 → excess 0.
        # Best (t_best, 2) untouched.
        t_best = _trade(entry_price=6000.0, remaining_quantity=2)  # +20
        t_mid = _trade(entry_price=6015.0, remaining_quantity=2)  # +5
        t_worst = _trade(entry_price=6025.0, remaining_quantity=2)  # -5
        trades = [t_best, t_mid, t_worst]

        full, partial = evaluate_margin_trim(trades, set(), 6020.0, max_open_contracts_overnight=3)
        assert len(full) == 1
        assert full[0].trade_id == t_worst["id"]
        assert len(partial) == 1
        assert partial[0].trade_id == t_mid["id"]
        assert partial[0].quantity == 1
        assert partial[0].exit_reason == "close_eod_due_to_margin_reqts"


# =============================================================================
# Stop on TP
# =============================================================================


def _tp_trade(
    *,
    direction: str = "long",
    entry_price: float = 6000.0,
    stop_price: float = 5940.0,
    stop_on_tp_points: float | None = 0,
    remaining_quantity: int = 3,
) -> dict:
    """Build a trade with a pending TP target and stop_on_tp configured."""
    stop_loss: dict = {"price": stop_price, "stop_on_tp_points": stop_on_tp_points}
    return _trade(
        direction=direction,
        entry_price=entry_price,
        remaining_quantity=remaining_quantity,
        quantity=remaining_quantity,
        exit_settings={
            "stop_loss": stop_loss,
            "targets": [
                {
                    "points": 20.0,
                    "quantity": 2,
                    "level": "rvw_d",
                    "origin": "auto",
                    "status": "pending",
                }
            ],
        },
    )


class TestStopOnTp:
    """Move stop closer to entry when first TP target fires."""

    def test_long_breakeven(self):
        """TP fires + stop_on_tp_points=0 → stop moves to entry price."""
        trade = _tp_trade(entry_price=6000.0, stop_price=5940.0, stop_on_tp_points=0)
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)

        assert len(ev.partial_closes) == 1
        assert ev.partial_closes[0].exit_reason == "tp:rvw_d"
        assert ev.tighter_stop is not None
        _, new_stop, level = ev.tighter_stop
        assert new_stop == 6000.0  # entry = breakeven
        assert level == "tighten_on_tp"

    def test_short_breakeven(self):
        """Short trade: TP fires → stop moves to entry price."""
        trade = _tp_trade(
            direction="short", entry_price=6000.0, stop_price=6060.0, stop_on_tp_points=0
        )
        ev = evaluate_trade(trade, 5975.0, NOW, False, None)

        assert len(ev.partial_closes) == 1
        assert ev.tighter_stop is not None
        _, new_stop, level = ev.tighter_stop
        assert new_stop == 6000.0
        assert level == "tighten_on_tp"

    def test_long_in_profit(self):
        """stop_on_tp_points=+5 → stop moves to 5pts in profit (above entry) for long."""
        trade = _tp_trade(entry_price=6000.0, stop_price=5940.0, stop_on_tp_points=5)
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)

        assert len(ev.partial_closes) == 1
        assert ev.tighter_stop is not None
        _, new_stop, level = ev.tighter_stop
        assert new_stop == 6005.0  # entry + 5 (profit side)
        assert level == "tighten_on_tp"

    def test_short_in_profit(self):
        """stop_on_tp_points=+5 → stop moves to 5pts in profit (below entry) for short."""
        trade = _tp_trade(
            direction="short", entry_price=6000.0, stop_price=6060.0, stop_on_tp_points=5
        )
        ev = evaluate_trade(trade, 5975.0, NOW, False, None)

        assert len(ev.partial_closes) == 1
        assert ev.tighter_stop is not None
        _, new_stop, _ = ev.tighter_stop
        assert new_stop == 5995.0  # entry - 5 (profit side)

    def test_long_negative_is_loss_side(self):
        """stop_on_tp_points=-10 → stop moves to 10pts in loss (below entry) for long."""
        trade = _tp_trade(entry_price=6000.0, stop_price=5940.0, stop_on_tp_points=-10)
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)

        assert ev.tighter_stop is not None
        _, new_stop, _ = ev.tighter_stop
        assert new_stop == 5990.0  # entry + (-10), still below entry

    def test_short_negative_is_loss_side(self):
        """stop_on_tp_points=-10 → stop moves to 10pts in loss (above entry) for short."""
        trade = _tp_trade(
            direction="short", entry_price=6000.0, stop_price=6060.0, stop_on_tp_points=-10
        )
        ev = evaluate_trade(trade, 5975.0, NOW, False, None)

        assert ev.tighter_stop is not None
        _, new_stop, _ = ev.tighter_stop
        assert new_stop == 6010.0  # entry - (-10), still above entry

    def test_disabled_when_none(self):
        """stop_on_tp_points=None → no stop move even when TP fires."""
        trade = _tp_trade(entry_price=6000.0, stop_price=5940.0, stop_on_tp_points=None)
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)

        assert len(ev.partial_closes) == 1
        assert ev.tighter_stop is None

    def test_no_move_when_stop_already_tighter(self):
        """Stop already at or better than target → no move."""
        trade = _tp_trade(
            entry_price=6000.0,
            stop_price=6002.0,  # already above entry (long)
            stop_on_tp_points=0,
        )
        ev = evaluate_trade(trade, 6025.0, NOW, False, None)

        assert len(ev.partial_closes) == 1
        assert ev.tighter_stop is None

    def test_no_move_when_no_partial_close(self):
        """No TP fired (price below target) → stop_on_tp doesn't trigger."""
        trade = _tp_trade(entry_price=6000.0, stop_price=5940.0, stop_on_tp_points=0)
        ev = evaluate_trade(trade, 6015.0, NOW, False, None)  # below 20pt target

        assert len(ev.partial_closes) == 0
        assert ev.tighter_stop is None

    def test_exit_reason_is_stop_on_tp(self):
        """When stop fires after stop_on_tp moved it, exit reason is 'stop_on_tp'."""
        trade = _trade(
            entry_price=6000.0,
            tighter_stop_triggered=True,
            exit_settings={
                "stop_loss": {
                    "price": 6000.0,  # at breakeven (stop_on_tp already moved it)
                    "level": "tighten_on_tp",
                    "stop_on_tp_points": 0,
                },
            },
        )
        ev = evaluate_trade(trade, 5999.0, NOW, False, None)  # price below stop

        assert ev.exit is not None
        assert ev.exit.reason == "tighten_on_tp"

    def test_exit_reason_tighter_stop_not_stop_on_tp(self):
        """When stop fires after regular tighter stop, reason is 'tighter_stop' not 'stop_on_tp'."""
        trade = _trade(
            entry_price=6000.0,
            tighter_stop_triggered=True,
            exit_settings={
                "stop_loss": {
                    "price": 5995.0,
                    "level": "tighten_on_in_profit",
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 20.0,
                        "stop_points": 5.0,
                    },
                },
            },
        )
        ev = evaluate_trade(trade, 5994.0, NOW, False, None)

        assert ev.exit is not None
        assert ev.exit.reason == "tighten_on_in_profit"
