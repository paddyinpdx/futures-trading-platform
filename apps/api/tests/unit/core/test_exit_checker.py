"""
Unit tests for exit rules module.

Tests exit condition checking logic for various exit modes:
- P&L % based exits
- Price level exits
"""

import pytest

# Skip if pydantic not installed (required by services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for exit_rules tests")

from datetime import datetime, timedelta

from schemas.trading_profiles import EMAExitSettings
from services.trading._exit_rules import (
    check_ema_exit,
    check_pnl_exit,
    check_price_exit,
)


class TestCheckPriceExitBullish:
    """Tests for check_price_exit with bullish trades."""

    def test_bullish_hits_target_on_price_rise(self):
        """Bullish trade should hit target when price rises above target."""
        result = check_price_exit(
            direction="bullish",
            current_price=6050.0,
            price_profit_target=6040.0,
            price_stop_loss=5990.0,
            pnl_pct=30.0,
            peak_pnl_pct=35.0,
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "price_target"

    def test_bullish_hits_stop_on_price_fall(self):
        """Bullish trade should hit stop when price falls below stop."""
        result = check_price_exit(
            direction="bullish",
            current_price=5985.0,
            price_profit_target=6040.0,
            price_stop_loss=5990.0,
            pnl_pct=-25.0,
            peak_pnl_pct=5.0,
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "price_stop"

    def test_bullish_no_exit_when_between_levels(self):
        """Bullish trade should not exit when price is between stop and target."""
        result = check_price_exit(
            direction="bullish",
            current_price=6020.0,
            price_profit_target=6040.0,
            price_stop_loss=5990.0,
            pnl_pct=15.0,
            peak_pnl_pct=20.0,
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is False
        assert result.exit_reason is None


class TestCheckPriceExitBearish:
    """Tests for check_price_exit with bearish trades."""

    def test_bearish_hits_target_on_price_fall(self):
        """Bearish trade should hit target when price falls below target."""
        result = check_price_exit(
            direction="bearish",
            current_price=5980.0,
            price_profit_target=5990.0,
            price_stop_loss=6040.0,
            pnl_pct=30.0,
            peak_pnl_pct=35.0,
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "price_target"

    def test_bearish_hits_stop_on_price_rise(self):
        """Bearish trade should hit stop when price rises above stop."""
        result = check_price_exit(
            direction="bearish",
            current_price=6045.0,
            price_profit_target=5990.0,
            price_stop_loss=6040.0,
            pnl_pct=-25.0,
            peak_pnl_pct=5.0,
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "price_stop"

    def test_bearish_no_exit_when_between_levels(self):
        """Bearish trade should not exit when price is between stop and target."""
        result = check_price_exit(
            direction="bearish",
            current_price=6010.0,
            price_profit_target=5990.0,
            price_stop_loss=6040.0,
            pnl_pct=15.0,
            peak_pnl_pct=20.0,
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is False


class TestCheckPriceExitBreakeven:
    """Tests for breakeven logic in check_price_exit."""

    def test_triggers_breakeven_on_pnl_threshold(self):
        """Should trigger breakeven when P&L exceeds threshold."""
        breakeven_config = {"enabled": True, "trigger_pct": 25, "lock_pct": 2}
        result = check_price_exit(
            direction="bullish",
            current_price=6020.0,
            price_profit_target=6050.0,
            price_stop_loss=5990.0,
            pnl_pct=30.0,  # Above 25% trigger
            peak_pnl_pct=30.0,
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config=breakeven_config,
            trailing_config={},
        )
        assert result.breakeven_just_triggered is True

    def test_bullish_uses_price_breakeven_when_triggered(self):
        """Bullish trade should use price_breakeven as stop when breakeven triggered."""
        result = check_price_exit(
            direction="bullish",
            current_price=6005.0,  # Below price_breakeven
            price_profit_target=6050.0,
            price_stop_loss=5990.0,
            pnl_pct=5.0,
            peak_pnl_pct=35.0,
            breakeven_triggered=True,
            breakeven_mode="price_level",
            price_breakeven=6010.0,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "price_breakeven"
        assert result.effective_stop == 6010.0

    def test_pnl_pct_breakeven_exit(self):
        """Should exit on breakeven when P&L drops to lock_pct."""
        breakeven_config = {"enabled": True, "trigger_pct": 25, "lock_pct": 2}
        result = check_price_exit(
            direction="bullish",
            current_price=6020.0,
            price_profit_target=6050.0,
            price_stop_loss=5990.0,
            pnl_pct=1.5,  # Below lock_pct of 2
            peak_pnl_pct=30.0,
            breakeven_triggered=True,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config=breakeven_config,
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "breakeven"


class TestCheckPriceExitTrailing:
    """Tests for trailing stop logic in check_price_exit."""

    def test_trailing_stop_triggers_when_pullback_exceeds_trail(self):
        """Should trigger trailing stop when P&L drops more than trail_pct from peak."""
        trailing_config = {"enabled": True, "trigger_pct": 30, "trail_pct": 15}
        result = check_price_exit(
            direction="bullish",
            current_price=6020.0,
            price_profit_target=None,  # No fixed target (runner mode)
            price_stop_loss=5990.0,
            pnl_pct=18.0,  # Peak was 40, trail_pct is 15, so stop at 25
            peak_pnl_pct=40.0,
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config={},
            trailing_config=trailing_config,
        )
        assert result.should_exit is True
        assert result.exit_reason == "trailing_stop"

    def test_trailing_stop_not_active_below_trigger(self):
        """Should not use trailing stop when peak P&L below trigger."""
        trailing_config = {"enabled": True, "trigger_pct": 30, "trail_pct": 15}
        result = check_price_exit(
            direction="bullish",
            current_price=6020.0,
            price_profit_target=None,
            price_stop_loss=5990.0,
            pnl_pct=10.0,
            peak_pnl_pct=25.0,  # Below 30% trigger
            breakeven_triggered=False,
            breakeven_mode="price_pct",
            price_breakeven=None,
            breakeven_config={},
            trailing_config=trailing_config,
        )
        assert result.should_exit is False


class TestCheckExitConditions:
    """Tests for check_pnl_exit (P&L % based)."""

    def test_hits_profit_target(self):
        """Should exit when P&L reaches profit target."""
        result = check_pnl_exit(
            pnl_pct=55.0,
            peak_pnl_pct=55.0,
            profit_target=50.0,
            stop_loss=30.0,
            breakeven_config={},
            trailing_config={},
            breakeven_triggered=False,
            minutes_to_close=120.0,
        )
        assert result.should_exit is True
        assert result.exit_reason == "target"

    def test_hits_stop_loss(self):
        """Should exit when P&L reaches stop loss."""
        result = check_pnl_exit(
            pnl_pct=-35.0,
            peak_pnl_pct=5.0,
            profit_target=50.0,
            stop_loss=30.0,
            breakeven_config={},
            trailing_config={},
            breakeven_triggered=False,
            minutes_to_close=120.0,
        )
        assert result.should_exit is True
        assert result.exit_reason == "stop_loss"

    def test_no_exit_between_levels(self):
        """Should not exit when P&L between stop and target."""
        result = check_pnl_exit(
            pnl_pct=25.0,
            peak_pnl_pct=30.0,
            profit_target=50.0,
            stop_loss=30.0,
            breakeven_config={},
            trailing_config={},
            breakeven_triggered=False,
            minutes_to_close=120.0,
        )
        assert result.should_exit is False

    def test_breakeven_trigger(self):
        """Should trigger breakeven at threshold."""
        breakeven_config = {"enabled": True, "trigger_pct": 25, "lock_pct": 2}
        result = check_pnl_exit(
            pnl_pct=28.0,
            peak_pnl_pct=28.0,
            profit_target=50.0,
            stop_loss=30.0,
            breakeven_config=breakeven_config,
            trailing_config={},
            breakeven_triggered=False,
            minutes_to_close=120.0,
        )
        assert result.breakeven_just_triggered is True
        assert result.should_exit is False  # Not exiting yet

    def test_breakeven_stop(self):
        """Should exit at breakeven stop after trigger."""
        breakeven_config = {"enabled": True, "trigger_pct": 25, "lock_pct": 2}
        result = check_pnl_exit(
            pnl_pct=-3.0,  # Below -lock_pct
            peak_pnl_pct=30.0,
            profit_target=50.0,
            stop_loss=30.0,
            breakeven_config=breakeven_config,
            trailing_config={},
            breakeven_triggered=True,
            minutes_to_close=120.0,
        )
        assert result.should_exit is True
        assert result.exit_reason == "breakeven"

    def test_trailing_stop(self):
        """Should exit on trailing stop."""
        trailing_config = {"enabled": True, "trigger_pct": 30, "trail_pct": 15}
        result = check_pnl_exit(
            pnl_pct=20.0,  # 25 below peak of 45
            peak_pnl_pct=45.0,
            profit_target=None,  # No fixed target
            stop_loss=30.0,
            breakeven_config={},
            trailing_config=trailing_config,
            breakeven_triggered=False,
            minutes_to_close=120.0,
        )
        assert result.should_exit is True
        assert result.exit_reason == "trailing_stop"
        assert result.trailing_stop == 30.0  # 45 - 15


class TestCheckEmaExit:
    """Tests for check_ema_exit function."""

    @pytest.fixture
    def ema_settings_immediate(self):
        """EMA settings with immediate exit (no reclaim window)."""
        return EMAExitSettings(enabled=True, timeframe="5m", period=8, reclaim_minutes=0)

    def test_bullish_below_ema_triggers_exit(self, ema_settings_immediate):
        """Bullish trade below EMA should trigger exit."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="bullish",
            current_price=5995.0,
            ema_price=6000.0,  # Price is below EMA
        )
        assert result.price_below_ema
        assert result.should_exit

    def test_bullish_above_ema_no_exit(self, ema_settings_immediate):
        """Bullish trade above EMA should not exit."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="bullish",
            current_price=6005.0,
            ema_price=6000.0,  # Price is above EMA
        )
        assert not result.price_below_ema
        assert not result.should_exit

    def test_bullish_at_ema_no_exit(self, ema_settings_immediate):
        """Bullish trade at exactly EMA should not exit."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="bullish",
            current_price=6000.0,
            ema_price=6000.0,  # Price equals EMA
        )
        assert not result.price_below_ema
        assert not result.should_exit

    def test_bearish_above_ema_triggers_exit(self, ema_settings_immediate):
        """Bearish trade above EMA should trigger exit."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="bearish",
            current_price=6005.0,
            ema_price=6000.0,  # Price is above EMA
        )
        assert result.price_below_ema
        assert result.should_exit

    def test_bearish_below_ema_no_exit(self, ema_settings_immediate):
        """Bearish trade below EMA should not exit."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="bearish",
            current_price=5995.0,
            ema_price=6000.0,  # Price is below EMA
        )
        assert not result.price_below_ema
        assert not result.should_exit

    def test_bearish_at_ema_no_exit(self, ema_settings_immediate):
        """Bearish trade at exactly EMA should not exit."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="bearish",
            current_price=6000.0,
            ema_price=6000.0,  # Price equals EMA
        )
        assert not result.price_below_ema
        assert not result.should_exit

    def test_returns_no_action_when_ema_missing(self, ema_settings_immediate):
        """Should return no action when EMA price is None."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="bullish",
            current_price=5995.0,
            ema_price=None,  # EMA not available
        )
        assert not result.price_below_ema
        assert not result.should_exit

    def test_handles_large_deviation(self, ema_settings_immediate):
        """Should handle large price deviation from EMA."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="bullish",
            current_price=5900.0,  # Far below EMA
            ema_price=6000.0,
        )
        assert result.price_below_ema
        assert result.should_exit

    def test_handles_unknown_direction(self, ema_settings_immediate):
        """Should not exit for unknown direction."""
        result = check_ema_exit(
            settings=ema_settings_immediate,
            direction="unknown",
            current_price=5995.0,
            ema_price=6000.0,
        )
        # Unknown direction doesn't match long/bullish or short/bearish,
        # so it's not considered "below" (wrong side)
        assert not result.price_below_ema
        assert not result.should_exit

    def test_disabled_settings_no_action(self):
        """Disabled EMA settings should return no action."""
        disabled_settings = EMAExitSettings(enabled=False, timeframe="5m", period=8)
        result = check_ema_exit(
            settings=disabled_settings,
            direction="bullish",
            current_price=5995.0,
            ema_price=6000.0,
        )
        assert not result.price_below_ema
        assert not result.should_exit

    def test_none_settings_no_action(self):
        """None settings should return no action."""
        result = check_ema_exit(
            settings=None,
            direction="bullish",
            current_price=5995.0,
            ema_price=6000.0,
        )
        assert not result.price_below_ema
        assert not result.should_exit


class TestCheckEmaExitReclaimWindow:
    """Tests for check_ema_exit function with reclaim window support."""

    @pytest.fixture
    def ema_settings(self):
        """Standard EMA exit settings with 10 minute reclaim window."""
        return EMAExitSettings(enabled=True, timeframe="5m", period=8, reclaim_minutes=10)

    @pytest.fixture
    def now(self):
        """Current time for tests."""
        return datetime(2026, 1, 22, 10, 0, 0)

    def test_disabled_returns_no_action(self, now):
        """Disabled EMA exit should return no action."""
        settings = EMAExitSettings(enabled=False, timeframe="5m", period=8, reclaim_minutes=10)
        result = check_ema_exit(
            settings=settings,
            direction="long",
            current_price=5995.0,
            ema_price=6000.0,
            ema_reclaim_start=None,
            current_time=now,
        )
        assert not result.price_below_ema
        assert not result.should_exit
        assert not result.reclaimed

    def test_price_above_ema_no_action(self, ema_settings, now):
        """Price above EMA should return no action for long."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="long",
            current_price=6005.0,  # Above EMA
            ema_price=6000.0,
            ema_reclaim_start=None,
            current_time=now,
        )
        assert not result.price_below_ema
        assert not result.should_exit
        assert not result.reclaimed

    def test_first_ema_loss_starts_reclaim_window(self, ema_settings, now):
        """First time losing EMA should start reclaim window, not exit."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="long",
            current_price=5995.0,  # Below EMA
            ema_price=6000.0,
            ema_reclaim_start=None,  # No existing reclaim window
            current_time=now,
        )
        assert result.price_below_ema
        assert not result.should_exit  # Should NOT exit yet
        assert not result.reclaimed

    def test_within_reclaim_window_no_exit(self, ema_settings, now):
        """Within reclaim window should not exit."""
        reclaim_start = now - timedelta(minutes=5)  # Started 5 min ago (within 10 min window)
        result = check_ema_exit(
            settings=ema_settings,
            direction="long",
            current_price=5995.0,  # Still below EMA
            ema_price=6000.0,
            ema_reclaim_start=reclaim_start,
            current_time=now,
        )
        assert result.price_below_ema
        assert not result.should_exit  # Still in window
        assert not result.reclaimed

    def test_reclaim_window_expired_triggers_exit(self, ema_settings, now):
        """Expired reclaim window should trigger exit."""
        reclaim_start = now - timedelta(minutes=11)  # Started 11 min ago (window is 10 min)
        result = check_ema_exit(
            settings=ema_settings,
            direction="long",
            current_price=5995.0,  # Still below EMA
            ema_price=6000.0,
            ema_reclaim_start=reclaim_start,
            current_time=now,
        )
        assert result.price_below_ema
        assert result.should_exit  # Window expired
        assert not result.reclaimed

    def test_price_reclaims_ema_within_window(self, ema_settings, now):
        """Price reclaiming EMA within window should return reclaimed=True."""
        reclaim_start = now - timedelta(minutes=5)  # In reclaim window
        result = check_ema_exit(
            settings=ema_settings,
            direction="long",
            current_price=6005.0,  # Back above EMA
            ema_price=6000.0,
            ema_reclaim_start=reclaim_start,  # Was in reclaim period
            current_time=now,
        )
        assert not result.price_below_ema
        assert not result.should_exit
        assert result.reclaimed  # Successfully reclaimed

    def test_zero_reclaim_minutes_exits_immediately(self, now):
        """Zero reclaim minutes should exit immediately on EMA loss."""
        settings = EMAExitSettings(enabled=True, timeframe="5m", period=8, reclaim_minutes=0)
        result = check_ema_exit(
            settings=settings,
            direction="long",
            current_price=5995.0,  # Below EMA
            ema_price=6000.0,
            ema_reclaim_start=None,
            current_time=now,
        )
        assert result.price_below_ema
        assert result.should_exit  # Immediate exit
        assert not result.reclaimed

    def test_short_direction_price_above_ema_triggers_reclaim(self, ema_settings, now):
        """Short trade with price above EMA should start reclaim window."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="short",
            current_price=6005.0,  # Above EMA (bad for short)
            ema_price=6000.0,
            ema_reclaim_start=None,
            current_time=now,
        )
        assert result.price_below_ema  # "below" means wrong side for the direction
        assert not result.should_exit  # Should start window, not exit
        assert not result.reclaimed

    def test_short_direction_reclaims_when_price_drops(self, ema_settings, now):
        """Short trade should reclaim when price drops back below EMA."""
        reclaim_start = now - timedelta(minutes=5)
        result = check_ema_exit(
            settings=ema_settings,
            direction="short",
            current_price=5995.0,  # Back below EMA (good for short)
            ema_price=6000.0,
            ema_reclaim_start=reclaim_start,
            current_time=now,
        )
        assert not result.price_below_ema  # Price is on correct side now
        assert not result.should_exit
        assert result.reclaimed

    def test_ema_price_none_returns_no_action(self, ema_settings, now):
        """Missing EMA price should return no action."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="long",
            current_price=5995.0,
            ema_price=None,  # EMA not available
            ema_reclaim_start=None,
            current_time=now,
        )
        assert not result.price_below_ema
        assert not result.should_exit
        assert not result.reclaimed

    def test_exactly_at_reclaim_boundary_exits(self, ema_settings, now):
        """At exactly reclaim_minutes should trigger exit."""
        reclaim_start = now - timedelta(minutes=10)  # Exactly 10 min (boundary)
        result = check_ema_exit(
            settings=ema_settings,
            direction="long",
            current_price=5995.0,  # Still below EMA
            ema_price=6000.0,
            ema_reclaim_start=reclaim_start,
            current_time=now,
        )
        assert result.price_below_ema
        assert result.should_exit  # At boundary should exit
        assert not result.reclaimed
