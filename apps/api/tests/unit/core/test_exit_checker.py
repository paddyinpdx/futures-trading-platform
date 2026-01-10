"""
Unit tests for exit_checker module.

Tests exit condition checking logic for various exit modes:
- Option % based exits
- SPX price based exits
- Option price level exits
"""

import pytest

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for exit_checker tests")

from core.exit_checker import (
    check_ema_exit,
    check_exit_conditions,
    check_option_price_exit,
    check_spx_price_exit,
)


class TestCheckOptionPriceExit:
    """Tests for check_option_price_exit function."""

    def test_returns_target_when_price_at_or_above_target(self):
        """Should return option_price_target when price >= target."""
        result = check_option_price_exit(
            current_option_price=5.50, stop_loss_option_price=2.00, profit_target_option_price=5.00
        )
        assert result == "option_price_target"

    def test_returns_stop_when_price_at_or_below_stop(self):
        """Should return option_price_stop when price <= stop."""
        result = check_option_price_exit(
            current_option_price=1.50, stop_loss_option_price=2.00, profit_target_option_price=5.00
        )
        assert result == "option_price_stop"

    def test_returns_none_when_price_between_stop_and_target(self):
        """Should return None when price is between stop and target."""
        result = check_option_price_exit(
            current_option_price=3.50, stop_loss_option_price=2.00, profit_target_option_price=5.00
        )
        assert result is None

    def test_target_takes_priority_over_stop(self):
        """Should check target before stop."""
        # Edge case: price at target
        result = check_option_price_exit(
            current_option_price=5.00,
            stop_loss_option_price=5.00,  # Same price
            profit_target_option_price=5.00,
        )
        assert result == "option_price_target"

    def test_handles_none_stop(self):
        """Should work when stop_loss_option_price is None."""
        result = check_option_price_exit(
            current_option_price=5.00, stop_loss_option_price=None, profit_target_option_price=4.00
        )
        assert result == "option_price_target"

    def test_handles_none_target(self):
        """Should work when profit_target_option_price is None."""
        result = check_option_price_exit(
            current_option_price=1.00, stop_loss_option_price=2.00, profit_target_option_price=None
        )
        assert result == "option_price_stop"

    def test_returns_none_when_both_none(self):
        """Should return None when both stop and target are None."""
        result = check_option_price_exit(
            current_option_price=3.00, stop_loss_option_price=None, profit_target_option_price=None
        )
        assert result is None


class TestCheckSpxPriceExitCall:
    """Tests for check_spx_price_exit with CALL options."""

    def test_call_hits_target_on_spx_rise(self):
        """CALL should hit target when SPX rises above target."""
        result = check_spx_price_exit(
            option_type="call",
            current_spx_price=6050.0,
            spx_profit_target=6040.0,
            spx_stop_loss=5990.0,
            pnl_pct=30.0,
            peak_pnl_pct=35.0,
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "spx_target"

    def test_call_hits_stop_on_spx_fall(self):
        """CALL should hit stop when SPX falls below stop."""
        result = check_spx_price_exit(
            option_type="call",
            current_spx_price=5985.0,
            spx_profit_target=6040.0,
            spx_stop_loss=5990.0,
            pnl_pct=-25.0,
            peak_pnl_pct=5.0,
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "spx_stop"

    def test_call_no_exit_when_between_levels(self):
        """CALL should not exit when SPX is between stop and target."""
        result = check_spx_price_exit(
            option_type="call",
            current_spx_price=6020.0,
            spx_profit_target=6040.0,
            spx_stop_loss=5990.0,
            pnl_pct=15.0,
            peak_pnl_pct=20.0,
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is False
        assert result.exit_reason is None


class TestCheckSpxPriceExitPut:
    """Tests for check_spx_price_exit with PUT options."""

    def test_put_hits_target_on_spx_fall(self):
        """PUT should hit target when SPX falls below target."""
        result = check_spx_price_exit(
            option_type="put",
            current_spx_price=5980.0,
            spx_profit_target=5990.0,
            spx_stop_loss=6040.0,
            pnl_pct=30.0,
            peak_pnl_pct=35.0,
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "spx_target"

    def test_put_hits_stop_on_spx_rise(self):
        """PUT should hit stop when SPX rises above stop."""
        result = check_spx_price_exit(
            option_type="put",
            current_spx_price=6045.0,
            spx_profit_target=5990.0,
            spx_stop_loss=6040.0,
            pnl_pct=-25.0,
            peak_pnl_pct=5.0,
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "spx_stop"

    def test_put_no_exit_when_between_levels(self):
        """PUT should not exit when SPX is between stop and target."""
        result = check_spx_price_exit(
            option_type="put",
            current_spx_price=6010.0,
            spx_profit_target=5990.0,
            spx_stop_loss=6040.0,
            pnl_pct=15.0,
            peak_pnl_pct=20.0,
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is False


class TestCheckSpxPriceExitBreakeven:
    """Tests for breakeven logic in check_spx_price_exit."""

    def test_triggers_breakeven_on_pnl_threshold(self):
        """Should trigger breakeven when P&L exceeds threshold."""
        breakeven_config = {"enabled": True, "trigger_pct": 25, "lock_pct": 2}
        result = check_spx_price_exit(
            option_type="call",
            current_spx_price=6020.0,
            spx_profit_target=6050.0,
            spx_stop_loss=5990.0,
            pnl_pct=30.0,  # Above 25% trigger
            peak_pnl_pct=30.0,
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config=breakeven_config,
            trailing_config={},
        )
        assert result.breakeven_just_triggered is True

    def test_call_uses_spx_breakeven_price_when_triggered(self):
        """CALL should use SPX breakeven price as stop when breakeven triggered."""
        result = check_spx_price_exit(
            option_type="call",
            current_spx_price=6005.0,  # Below spx_breakeven_price
            spx_profit_target=6050.0,
            spx_stop_loss=5990.0,
            pnl_pct=5.0,
            peak_pnl_pct=35.0,
            breakeven_triggered=True,
            breakeven_mode="spx_price",
            spx_breakeven_price=6010.0,
            breakeven_config={},
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "spx_breakeven"
        assert result.effective_stop == 6010.0

    def test_option_pct_breakeven_exit(self):
        """Should exit on breakeven when P&L drops to lock_pct."""
        breakeven_config = {"enabled": True, "trigger_pct": 25, "lock_pct": 2}
        result = check_spx_price_exit(
            option_type="call",
            current_spx_price=6020.0,
            spx_profit_target=6050.0,
            spx_stop_loss=5990.0,
            pnl_pct=1.5,  # Below lock_pct of 2
            peak_pnl_pct=30.0,
            breakeven_triggered=True,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config=breakeven_config,
            trailing_config={},
        )
        assert result.should_exit is True
        assert result.exit_reason == "breakeven"


class TestCheckSpxPriceExitTrailing:
    """Tests for trailing stop logic in check_spx_price_exit."""

    def test_trailing_stop_triggers_when_pullback_exceeds_trail(self):
        """Should trigger trailing stop when P&L drops more than trail_pct from peak."""
        trailing_config = {"enabled": True, "trigger_pct": 30, "trail_pct": 15}
        result = check_spx_price_exit(
            option_type="call",
            current_spx_price=6020.0,
            spx_profit_target=None,  # No fixed target (runner mode)
            spx_stop_loss=5990.0,
            pnl_pct=18.0,  # Peak was 40, trail_pct is 15, so stop at 25
            peak_pnl_pct=40.0,
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config={},
            trailing_config=trailing_config,
        )
        assert result.should_exit is True
        assert result.exit_reason == "trailing_stop"

    def test_trailing_stop_not_active_below_trigger(self):
        """Should not use trailing stop when peak P&L below trigger."""
        trailing_config = {"enabled": True, "trigger_pct": 30, "trail_pct": 15}
        result = check_spx_price_exit(
            option_type="call",
            current_spx_price=6020.0,
            spx_profit_target=None,
            spx_stop_loss=5990.0,
            pnl_pct=10.0,
            peak_pnl_pct=25.0,  # Below 30% trigger
            breakeven_triggered=False,
            breakeven_mode="option_pct",
            spx_breakeven_price=None,
            breakeven_config={},
            trailing_config=trailing_config,
        )
        assert result.should_exit is False


class TestCheckExitConditions:
    """Tests for check_exit_conditions (option % based)."""

    def test_hits_profit_target(self):
        """Should exit when P&L reaches profit target."""
        result = check_exit_conditions(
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
        result = check_exit_conditions(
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
        result = check_exit_conditions(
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
        result = check_exit_conditions(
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
        result = check_exit_conditions(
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
        result = check_exit_conditions(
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

    def test_bullish_below_ema_triggers_exit(self):
        """Bullish trade below EMA should trigger exit."""
        result = check_ema_exit(
            direction="bullish",
            current_price=5995.0,
            ema_price=6000.0,  # Price is below EMA
        )
        assert result == "lost_ema"

    def test_bullish_above_ema_no_exit(self):
        """Bullish trade above EMA should not exit."""
        result = check_ema_exit(
            direction="bullish",
            current_price=6005.0,
            ema_price=6000.0,  # Price is above EMA
        )
        assert result is None

    def test_bullish_at_ema_no_exit(self):
        """Bullish trade at exactly EMA should not exit."""
        result = check_ema_exit(
            direction="bullish",
            current_price=6000.0,
            ema_price=6000.0,  # Price equals EMA
        )
        assert result is None

    def test_bearish_above_ema_triggers_exit(self):
        """Bearish trade above EMA should trigger exit."""
        result = check_ema_exit(
            direction="bearish",
            current_price=6005.0,
            ema_price=6000.0,  # Price is above EMA
        )
        assert result == "lost_ema"

    def test_bearish_below_ema_no_exit(self):
        """Bearish trade below EMA should not exit."""
        result = check_ema_exit(
            direction="bearish",
            current_price=5995.0,
            ema_price=6000.0,  # Price is below EMA
        )
        assert result is None

    def test_bearish_at_ema_no_exit(self):
        """Bearish trade at exactly EMA should not exit."""
        result = check_ema_exit(
            direction="bearish",
            current_price=6000.0,
            ema_price=6000.0,  # Price equals EMA
        )
        assert result is None

    def test_returns_none_when_ema_missing(self):
        """Should return None when EMA price is None."""
        result = check_ema_exit(
            direction="bullish",
            current_price=5995.0,
            ema_price=None,  # EMA not available
        )
        assert result is None

    def test_handles_large_deviation(self):
        """Should handle large price deviation from EMA."""
        result = check_ema_exit(
            direction="bullish",
            current_price=5900.0,  # Far below EMA
            ema_price=6000.0,
        )
        assert result == "lost_ema"

    def test_handles_unknown_direction(self):
        """Should not exit for unknown direction."""
        result = check_ema_exit(
            direction="unknown",
            current_price=5995.0,
            ema_price=6000.0,
        )
        assert result is None
