"""
Unit tests for exit rules.

Tests stop loss checking with absolute stop price.

Note: These tests require pydantic to be installed. They will be skipped
if pydantic is not available (e.g., when running from outside docker).
"""

import pytest

# Skip all tests in this module if pydantic isn't available
pydantic = pytest.importorskip("pydantic", reason="pydantic required for exit rules tests")

from services.trading._exit_rules import (
    check_stop_loss,
    check_take_profit,
    check_tighter_stop,
)


# =============================================================================
# Tests for check_stop_loss with absolute stop price
# =============================================================================


class TestCheckStopLossLong:
    """Test stop loss checks for long/bullish trades."""

    def test_long_stop_loss_triggered(self):
        """Long stop loss exits at current price when price has gapped through."""
        result = check_stop_loss(
            stop_price=5990.0,
            current_price=5985.0,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 5985.0

    def test_long_stop_loss_not_triggered(self):
        """Long stop loss should NOT trigger when price is above stop level."""
        result = check_stop_loss(
            stop_price=5990.0,
            current_price=5995.0,
            direction="long",
        )
        assert result.triggered is False

    def test_long_stop_loss_at_exact_level(self):
        """Long stop loss triggers at exact stop level."""
        result = check_stop_loss(
            stop_price=5990.0,
            current_price=5990.0,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 5990.0

    def test_bullish_direction_same_as_long(self):
        """'bullish' direction should work same as 'long'."""
        result = check_stop_loss(
            stop_price=5990.0,
            current_price=5985.0,
            direction="bullish",
        )
        assert result.triggered is True
        assert result.exit_price == 5985.0

    def test_long_moved_stop_above_market_exits_at_current(self):
        """
        Regression for the stale_trade_be asymmetry: when a stop is moved
        above current price (e.g. to entry while trade is adverse), the exit
        must price at current_price, not at the phantom stop level.
        """
        result = check_stop_loss(
            stop_price=24979.0,
            current_price=24923.75,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 24923.75


class TestCheckStopLossShort:
    """Test stop loss checks for short/bearish trades."""

    def test_short_stop_loss_triggered(self):
        """Short stop loss exits at current price when price has gapped through."""
        result = check_stop_loss(
            stop_price=6010.0,
            current_price=6015.0,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 6015.0

    def test_short_stop_loss_not_triggered(self):
        """Short stop loss should NOT trigger when price is below stop level."""
        result = check_stop_loss(
            stop_price=6010.0,
            current_price=6005.0,
            direction="short",
        )
        assert result.triggered is False

    def test_short_stop_loss_at_exact_level(self):
        """Short stop loss triggers at exact stop level."""
        result = check_stop_loss(
            stop_price=6010.0,
            current_price=6010.0,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 6010.0

    def test_bearish_direction_same_as_short(self):
        """'bearish' direction should work same as 'short'."""
        result = check_stop_loss(
            stop_price=6010.0,
            current_price=6015.0,
            direction="bearish",
        )
        assert result.triggered is True
        assert result.exit_price == 6015.0

    def test_short_moved_stop_below_market_exits_at_current(self):
        """
        Mirror of the stale_trade_be regression for shorts: stop moved below
        current price must price the exit at current_price.
        """
        result = check_stop_loss(
            stop_price=25067.0,
            current_price=25120.25,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 25120.25


class TestCheckStopLossNone:
    """Test stop loss with None value."""

    def test_none_stop_loss_returns_not_triggered(self):
        """None stop_price should return triggered=False."""
        result = check_stop_loss(
            stop_price=None,
            current_price=5985.0,
            direction="long",
        )
        assert result.triggered is False


class TestCheckStopLossCleanCross:
    """Stop fill-realism adjustment using prev_price (backtest downsampling fix).

    When prev_price was on the correct side of the stop and current crosses past,
    the resting-stop order would have filled near stop_price. Without the prev
    sample we fall back to the pessimistic current_price fill.
    """

    def test_short_clean_cross_fills_at_stop(self):
        """Short: prev below stop, current gapped past stop → fill at stop_price.

        Reproduces the production scenario (trade 77d6b8ed): 5-sec sample
        showed price gap from 26636 to 26738 past a 26668 stop; real IBKR
        fill would be ~26668, not 26738.
        """
        result = check_stop_loss(
            stop_price=26668.25,
            current_price=26738.25,
            direction="short",
            prev_price=26636.25,
        )
        assert result.triggered is True
        assert result.exit_price == 26668.25

    def test_short_already_past_stop_fills_at_current(self):
        """Short: prev already above stop → stop was behind market, fill at current.

        Covers the stale_trade_be case where the stop is moved to entry while
        price is already adverse.
        """
        result = check_stop_loss(
            stop_price=26608.0,
            current_price=26620.0,
            direction="short",
            prev_price=26615.0,
        )
        assert result.triggered is True
        assert result.exit_price == 26620.0

    def test_long_clean_cross_fills_at_stop(self):
        """Long: prev above stop, current gapped below → fill at stop_price."""
        result = check_stop_loss(
            stop_price=6000.0,
            current_price=5940.0,
            direction="long",
            prev_price=6005.0,
        )
        assert result.triggered is True
        assert result.exit_price == 6000.0

    def test_long_already_past_stop_fills_at_current(self):
        """Long: prev already below stop → stop was behind market, fill at current."""
        result = check_stop_loss(
            stop_price=5990.0,
            current_price=5985.0,
            direction="long",
            prev_price=5988.0,
        )
        assert result.triggered is True
        assert result.exit_price == 5985.0

    def test_short_prev_exactly_at_stop_fills_at_current(self):
        """Short: prev == stop counts as already-triggered (strict < test).

        A prev tick at exactly stop_price means the stop already triggered
        but was missed; current is a later sample. Book the adverse fill.
        """
        result = check_stop_loss(
            stop_price=6010.0,
            current_price=6020.0,
            direction="short",
            prev_price=6010.0,
        )
        assert result.triggered is True
        assert result.exit_price == 6020.0

    def test_long_prev_exactly_at_stop_fills_at_current(self):
        """Long: prev == stop counts as already-triggered."""
        result = check_stop_loss(
            stop_price=5990.0,
            current_price=5980.0,
            direction="long",
            prev_price=5990.0,
        )
        assert result.triggered is True
        assert result.exit_price == 5980.0

    def test_no_prev_price_preserves_old_behavior_short(self):
        """prev_price=None falls back to pessimistic max(stop, current) for shorts."""
        result = check_stop_loss(
            stop_price=6010.0,
            current_price=6050.0,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 6050.0

    def test_no_prev_price_preserves_old_behavior_long(self):
        """prev_price=None falls back to pessimistic min(stop, current) for longs."""
        result = check_stop_loss(
            stop_price=5990.0,
            current_price=5950.0,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 5950.0

    def test_clean_cross_not_triggered_when_still_on_correct_side(self):
        """Short: prev below stop, current still below stop → not triggered."""
        result = check_stop_loss(
            stop_price=6010.0,
            current_price=6005.0,
            direction="short",
            prev_price=6000.0,
        )
        assert result.triggered is False


# =============================================================================
# Tests for check_take_profit with float-based points
# =============================================================================


class TestCheckTakeProfitLong:
    """Test take profit checks for long/bullish trades."""

    def test_long_take_profit_triggered(self):
        """Long take profit triggers when price rises above target."""
        # Entry at 6000, target at +20 pts = 6020, current price at 6025 (above target)
        result = check_take_profit(
            take_profit_points=20.0,
            current_price=6025.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 6020.0  # Exit at target level, not current price

    def test_long_take_profit_at_exact_target(self):
        """Long take profit triggers at exactly the target price."""
        result = check_take_profit(
            take_profit_points=20.0,
            current_price=6020.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 6020.0

    def test_long_take_profit_not_triggered(self):
        """Long take profit should NOT trigger when price is below target."""
        # Entry at 6000, target at 6020, current price at 6015 (below target)
        result = check_take_profit(
            take_profit_points=20.0,
            current_price=6015.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is False

    def test_bullish_direction_same_as_long(self):
        """'bullish' direction should work same as 'long' for take profit."""
        result = check_take_profit(
            take_profit_points=20.0,
            current_price=6025.0,
            entry_price=6000.0,
            direction="bullish",
        )
        assert result.triggered is True
        assert result.exit_price == 6020.0


class TestCheckTakeProfitShort:
    """Test take profit checks for short/bearish trades."""

    def test_short_take_profit_triggered(self):
        """Short take profit triggers when price falls below target."""
        # Entry at 6000, target at +20 pts = 5980 (20 BELOW for short), current price at 5975
        result = check_take_profit(
            take_profit_points=20.0,
            current_price=5975.0,
            entry_price=6000.0,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 5980.0  # Exit at target level

    def test_short_take_profit_at_exact_target(self):
        """Short take profit triggers at exactly the target price."""
        result = check_take_profit(
            take_profit_points=20.0,
            current_price=5980.0,
            entry_price=6000.0,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 5980.0

    def test_short_take_profit_not_triggered(self):
        """Short take profit should NOT trigger when price is above target."""
        # Entry at 6000, target at 5980 (for short), current price at 5985 (above target)
        result = check_take_profit(
            take_profit_points=20.0,
            current_price=5985.0,
            entry_price=6000.0,
            direction="short",
        )
        assert result.triggered is False

    def test_bearish_direction_same_as_short(self):
        """'bearish' direction should work same as 'short' for take profit."""
        result = check_take_profit(
            take_profit_points=20.0,
            current_price=5975.0,
            entry_price=6000.0,
            direction="bearish",
        )
        assert result.triggered is True
        assert result.exit_price == 5980.0


class TestCheckTakeProfitNone:
    """Test take profit with None value."""

    def test_none_take_profit_returns_not_triggered(self):
        """None take_profit_points should return triggered=False."""
        result = check_take_profit(
            take_profit_points=None,
            current_price=6025.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is False


# =============================================================================
# Tests for check_tighter_stop
# =============================================================================


class TestCheckTighterStopLong:
    """Tests for tighter stop on long/bullish trades."""

    def test_long_triggers_at_profit_threshold(self):
        """Long trade triggers tighter stop when up by trigger_points."""
        result = check_tighter_stop(
            trigger_points=10.0,
            stop_points=5.0,
            current_price=6010.0,  # Up 10 points from entry
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is True
        assert result.stop_points == 5.0

    def test_long_not_triggered_below_threshold(self):
        """Long trade does not trigger when below profit threshold."""
        result = check_tighter_stop(
            trigger_points=10.0,
            stop_points=5.0,
            current_price=6008.0,  # Only up 8 points
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is False

    def test_long_triggers_above_threshold(self):
        """Long trade triggers when well above threshold."""
        result = check_tighter_stop(
            trigger_points=10.0,
            stop_points=3.0,
            current_price=6020.0,  # Up 20 points
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is True
        assert result.stop_points == 3.0

    def test_bullish_direction_same_as_long(self):
        """'bullish' direction works same as 'long'."""
        result = check_tighter_stop(
            trigger_points=10.0,
            stop_points=5.0,
            current_price=6010.0,
            entry_price=6000.0,
            direction="bullish",
            already_triggered=False,
        )
        assert result.triggered is True


class TestCheckTighterStopShort:
    """Tests for tighter stop on short/bearish trades."""

    def test_short_triggers_at_profit_threshold(self):
        """Short trade triggers tighter stop when up by trigger_points."""
        result = check_tighter_stop(
            trigger_points=10.0,
            stop_points=5.0,
            current_price=5990.0,  # Down 10 points = profit for short
            entry_price=6000.0,
            direction="short",
            already_triggered=False,
        )
        assert result.triggered is True
        assert result.stop_points == 5.0

    def test_short_not_triggered_below_threshold(self):
        """Short trade does not trigger when below profit threshold."""
        result = check_tighter_stop(
            trigger_points=10.0,
            stop_points=5.0,
            current_price=5995.0,  # Only down 5 points
            entry_price=6000.0,
            direction="short",
            already_triggered=False,
        )
        assert result.triggered is False

    def test_bearish_direction_same_as_short(self):
        """'bearish' direction works same as 'short'."""
        result = check_tighter_stop(
            trigger_points=10.0,
            stop_points=5.0,
            current_price=5990.0,
            entry_price=6000.0,
            direction="bearish",
            already_triggered=False,
        )
        assert result.triggered is True


class TestCheckTighterStopAlreadyTriggered:
    """Tests for tighter stop when already triggered."""

    def test_returns_not_triggered_when_already_triggered(self):
        """Should return triggered=False when already triggered (stop already moved)."""
        result = check_tighter_stop(
            trigger_points=10.0,
            stop_points=5.0,
            current_price=6015.0,  # Well above threshold
            entry_price=6000.0,
            direction="long",
            already_triggered=True,
        )
        assert result.triggered is False


class TestCheckTighterStopZeroStopPoints:
    """Tests for tighter stop with stop_points=0 (equivalent to old breakeven)."""

    def test_zero_stop_points_triggers(self):
        """stop_points=0 means move stop to entry (breakeven behavior)."""
        result = check_tighter_stop(
            trigger_points=15.0,
            stop_points=0.0,
            current_price=6015.0,  # Up 15 points
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is True
        assert result.stop_points == 0.0
