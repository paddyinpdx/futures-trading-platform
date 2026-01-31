"""
Unit tests for exit rules.

Tests the simplified stop loss checking (float-based points from entry).

Note: These tests require pydantic to be installed. They will be skipped
if pydantic is not available (e.g., when running from outside docker).
"""

import pytest

# Skip all tests in this module if pydantic isn't available
pydantic = pytest.importorskip("pydantic", reason="pydantic required for exit rules tests")

from services.trading._exit_rules import (
    check_stop_loss,
    check_take_profit,
    check_breakeven,
    check_trailing_stop,
)
from schemas.trading_profiles import (
    BreakevenSettings,
    TrailingSettings,
)


# =============================================================================
# Tests for check_stop_loss with float-based points
# =============================================================================


class TestCheckStopLossLong:
    """Test stop loss checks for long/bullish trades."""

    def test_long_stop_loss_triggered(self):
        """Long stop loss triggers when price falls below stop level."""
        # Entry at 6000, stop at -10 pts = 5990, current price at 5985 (below stop)
        result = check_stop_loss(
            stop_loss_points=-10.0,
            current_price=5985.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 5990.0  # Exit at stop level, not current price

    def test_long_stop_loss_not_triggered(self):
        """Long stop loss should NOT trigger when price is above stop level."""
        # Entry at 6000, stop at -10 pts = 5990, current price at 5995 (above stop)
        result = check_stop_loss(
            stop_loss_points=-10.0,
            current_price=5995.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is False

    def test_long_stop_loss_at_exact_level(self):
        """Long stop loss triggers at exact stop level."""
        # Entry at 6000, stop at -10 pts = 5990, current price exactly at 5990
        result = check_stop_loss(
            stop_loss_points=-10.0,
            current_price=5990.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 5990.0

    def test_bullish_direction_same_as_long(self):
        """'bullish' direction should work same as 'long'."""
        result = check_stop_loss(
            stop_loss_points=-10.0,
            current_price=5985.0,
            entry_price=6000.0,
            direction="bullish",
        )
        assert result.triggered is True
        assert result.exit_price == 5990.0


class TestCheckStopLossShort:
    """Test stop loss checks for short/bearish trades."""

    def test_short_stop_loss_triggered(self):
        """Short stop loss triggers when price rises above stop level."""
        # Entry at 6000, stop at -10 pts means 10 ABOVE entry for short = 6010
        # Current price at 6015 (above stop)
        result = check_stop_loss(
            stop_loss_points=-10.0,
            current_price=6015.0,
            entry_price=6000.0,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 6010.0  # Exit at stop level, not current price

    def test_short_stop_loss_not_triggered(self):
        """Short stop loss should NOT trigger when price is below stop level."""
        # Entry at 6000, stop at 6010 (for short), current price at 6005 (below stop)
        result = check_stop_loss(
            stop_loss_points=-10.0,
            current_price=6005.0,
            entry_price=6000.0,
            direction="short",
        )
        assert result.triggered is False

    def test_short_stop_loss_at_exact_level(self):
        """Short stop loss triggers at exact stop level."""
        # Entry at 6000, stop at 6010 (for short), current price exactly at 6010
        result = check_stop_loss(
            stop_loss_points=-10.0,
            current_price=6010.0,
            entry_price=6000.0,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 6010.0

    def test_bearish_direction_same_as_short(self):
        """'bearish' direction should work same as 'short'."""
        result = check_stop_loss(
            stop_loss_points=-10.0,
            current_price=6015.0,
            entry_price=6000.0,
            direction="bearish",
        )
        assert result.triggered is True
        assert result.exit_price == 6010.0


class TestCheckStopLossNone:
    """Test stop loss with None value."""

    def test_none_stop_loss_returns_not_triggered(self):
        """None stop_loss_points should return triggered=False."""
        result = check_stop_loss(
            stop_loss_points=None,
            current_price=5985.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is False


class TestCheckStopLossPositive:
    """Test stop loss with positive points (profit protection/breakeven)."""

    def test_long_positive_stop_triggers_above_entry(self):
        """Long trade with positive stop (+5) triggers when price falls to entry+5."""
        # This is for profit protection - stop 5 pts above entry
        # Entry at 6000, stop at +5 pts = 6005
        # Price at 6003 - below the 6005 stop, should trigger
        result = check_stop_loss(
            stop_loss_points=5.0,
            current_price=6003.0,
            entry_price=6000.0,
            direction="long",
        )
        assert result.triggered is True
        assert result.exit_price == 6005.0

    def test_short_positive_stop_triggers_below_entry(self):
        """Short trade with positive stop (+5) triggers when price rises to entry-5."""
        # Entry at 6000, stop at +5 pts = 5995 for short (5 pts in profit direction)
        # Price at 5997 - above the 5995 stop, should trigger
        result = check_stop_loss(
            stop_loss_points=5.0,
            current_price=5997.0,
            entry_price=6000.0,
            direction="short",
        )
        assert result.triggered is True
        assert result.exit_price == 5995.0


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
# Tests for check_breakeven (new simplified breakeven)
# =============================================================================


class TestCheckBreakevenPoints:
    """Tests for breakeven with points-based trigger."""

    def test_long_breakeven_triggers_on_points_threshold(self):
        """Long trade should trigger breakeven when up by specified points."""
        settings = BreakevenSettings(
            enabled=True,
            trigger_type="points",
            trigger_value=10.0,
        )
        result = check_breakeven(
            settings=settings,
            current_price=6010.0,  # Up 10 points from entry
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is True
        assert result.active is True
        assert result.lock_pct == 0.0  # Simplified: no lock

    def test_long_breakeven_not_triggered_below_threshold(self):
        """Long trade should not trigger when below points threshold."""
        settings = BreakevenSettings(
            enabled=True,
            trigger_type="points",
            trigger_value=10.0,
        )
        result = check_breakeven(
            settings=settings,
            current_price=6008.0,  # Only up 8 points
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is False
        assert result.active is False

    def test_short_breakeven_triggers_on_points_threshold(self):
        """Short trade should trigger breakeven when up by specified points."""
        settings = BreakevenSettings(
            enabled=True,
            trigger_type="points",
            trigger_value=10.0,
        )
        result = check_breakeven(
            settings=settings,
            current_price=5990.0,  # Down 10 points = profit for short
            entry_price=6000.0,
            direction="short",
            already_triggered=False,
        )
        assert result.triggered is True
        assert result.active is True

    def test_short_breakeven_not_triggered_below_threshold(self):
        """Short trade should not trigger when below points threshold."""
        settings = BreakevenSettings(
            enabled=True,
            trigger_type="points",
            trigger_value=10.0,
        )
        result = check_breakeven(
            settings=settings,
            current_price=5995.0,  # Only down 5 points
            entry_price=6000.0,
            direction="short",
            already_triggered=False,
        )
        assert result.triggered is False
        assert result.active is False


class TestCheckBreakevenPercentage:
    """Tests for breakeven with percentage-based trigger."""

    def test_long_breakeven_triggers_on_percentage_threshold(self):
        """Long trade should trigger breakeven when up by specified percentage."""
        settings = BreakevenSettings(
            enabled=True,
            trigger_type="percentage",
            trigger_value=0.5,  # 0.5% of entry price
        )
        # Entry 6000, 0.5% = 30 points, so price needs to be 6030+
        result = check_breakeven(
            settings=settings,
            current_price=6030.0,
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is True
        assert result.active is True

    def test_long_breakeven_not_triggered_below_percentage(self):
        """Long trade should not trigger when below percentage threshold."""
        settings = BreakevenSettings(
            enabled=True,
            trigger_type="percentage",
            trigger_value=0.5,  # 0.5% of entry price = 30 points
        )
        result = check_breakeven(
            settings=settings,
            current_price=6020.0,  # Only 0.33%
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is False
        assert result.active is False

    def test_short_breakeven_triggers_on_percentage_threshold(self):
        """Short trade should trigger breakeven when up by specified percentage."""
        settings = BreakevenSettings(
            enabled=True,
            trigger_type="percentage",
            trigger_value=0.5,  # 0.5% of entry price = 30 points
        )
        result = check_breakeven(
            settings=settings,
            current_price=5970.0,  # Down 30 points = 0.5% profit for short
            entry_price=6000.0,
            direction="short",
            already_triggered=False,
        )
        assert result.triggered is True
        assert result.active is True


class TestCheckBreakevenAlreadyTriggered:
    """Tests for breakeven when already triggered."""

    def test_returns_active_when_already_triggered(self):
        """Should return active=True but triggered=False when already triggered."""
        settings = BreakevenSettings(
            enabled=True,
            trigger_type="points",
            trigger_value=10.0,
        )
        result = check_breakeven(
            settings=settings,
            current_price=6015.0,
            entry_price=6000.0,
            direction="long",
            already_triggered=True,
        )
        assert result.triggered is False  # Already triggered, not triggering again
        assert result.active is True  # But still active


class TestCheckBreakevenDisabled:
    """Tests for disabled breakeven."""

    def test_disabled_returns_inactive(self):
        """Disabled breakeven should return inactive."""
        settings = BreakevenSettings(
            enabled=False,
            trigger_type="points",
            trigger_value=10.0,
        )
        result = check_breakeven(
            settings=settings,
            current_price=6050.0,  # Way above threshold
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is False
        assert result.active is False

    def test_none_settings_returns_inactive(self):
        """None settings should return inactive."""
        result = check_breakeven(
            settings=None,
            current_price=6050.0,
            entry_price=6000.0,
            direction="long",
            already_triggered=False,
        )
        assert result.triggered is False
        assert result.active is False


# =============================================================================
# Tests for check_trailing_stop
# =============================================================================


class TestCheckTrailingStopTrigger:
    """Tests for trailing stop trigger logic."""

    def test_trailing_triggers_when_pnl_drops_below_trail(self):
        """Trailing stop triggers when P&L drops trail_pct below peak."""
        settings = TrailingSettings(
            enabled=True,
            trigger_pct=30.0,  # Activate at 30% profit
            trail_pct=15.0,  # Trail 15% behind peak
        )
        # Peak was 35%, current is 19% (dropped 16% from peak)
        # Trailing stop level = 35 - 15 = 20%
        # 19% <= 20%, so should trigger
        result = check_trailing_stop(
            settings=settings,
            pnl_pct=19.0,
            peak_pnl_pct=35.0,
        )
        assert result == "trailing_stop"

    def test_trailing_does_not_trigger_above_trail(self):
        """Trailing stop does not trigger when P&L is above trail level."""
        settings = TrailingSettings(
            enabled=True,
            trigger_pct=30.0,
            trail_pct=15.0,
        )
        # Peak was 35%, current is 22% (dropped 13% from peak)
        # Trailing stop level = 35 - 15 = 20%
        # 22% > 20%, should not trigger
        result = check_trailing_stop(
            settings=settings,
            pnl_pct=22.0,
            peak_pnl_pct=35.0,
        )
        assert result is None

    def test_trailing_triggers_at_exact_trail_level(self):
        """Trailing stop triggers when P&L equals trail level exactly."""
        settings = TrailingSettings(
            enabled=True,
            trigger_pct=30.0,
            trail_pct=15.0,
        )
        # Peak was 35%, trail level = 20%, current is exactly 20%
        result = check_trailing_stop(
            settings=settings,
            pnl_pct=20.0,
            peak_pnl_pct=35.0,
        )
        assert result == "trailing_stop"


class TestCheckTrailingStopActivation:
    """Tests for trailing stop activation threshold."""

    def test_trailing_not_active_below_trigger(self):
        """Trailing stop does not activate if peak never reached trigger."""
        settings = TrailingSettings(
            enabled=True,
            trigger_pct=30.0,
            trail_pct=15.0,
        )
        # Peak was only 25%, hasn't reached trigger_pct of 30%
        # Even if P&L dropped a lot, trailing is not active yet
        result = check_trailing_stop(
            settings=settings,
            pnl_pct=10.0,  # Dropped from 25% to 10%
            peak_pnl_pct=25.0,
        )
        assert result is None

    def test_trailing_activates_at_exact_trigger(self):
        """Trailing stop activates when peak reaches exactly trigger_pct."""
        settings = TrailingSettings(
            enabled=True,
            trigger_pct=30.0,
            trail_pct=15.0,
        )
        # Peak reached exactly 30%, trailing is now active
        # Trail level = 30 - 15 = 15%
        # Current 14% <= 15%, should trigger
        result = check_trailing_stop(
            settings=settings,
            pnl_pct=14.0,
            peak_pnl_pct=30.0,
        )
        assert result == "trailing_stop"


class TestCheckTrailingStopDisabled:
    """Tests for disabled trailing stop."""

    def test_disabled_returns_none(self):
        """Disabled trailing stop should return None."""
        settings = TrailingSettings(
            enabled=False,
            trigger_pct=30.0,
            trail_pct=15.0,
        )
        result = check_trailing_stop(
            settings=settings,
            pnl_pct=10.0,
            peak_pnl_pct=50.0,  # Would trigger if enabled
        )
        assert result is None

    def test_none_settings_returns_none(self):
        """None settings should return None."""
        result = check_trailing_stop(
            settings=None,
            pnl_pct=10.0,
            peak_pnl_pct=50.0,
        )
        assert result is None


class TestCheckTrailingStopEdgeCases:
    """Tests for trailing stop edge cases."""

    def test_pnl_at_peak(self):
        """No trigger when P&L equals peak (hasn't dropped at all)."""
        settings = TrailingSettings(
            enabled=True,
            trigger_pct=30.0,
            trail_pct=15.0,
        )
        # P&L at peak, no drop yet
        result = check_trailing_stop(
            settings=settings,
            pnl_pct=40.0,
            peak_pnl_pct=40.0,
        )
        assert result is None

    def test_negative_pnl_after_activation(self):
        """Trailing triggers even with negative P&L after peak reached trigger."""
        settings = TrailingSettings(
            enabled=True,
            trigger_pct=30.0,
            trail_pct=15.0,
        )
        # Peak was 35% (above trigger), but P&L dropped to -5%
        # Trail level = 35 - 15 = 20%
        # -5% <= 20%, should trigger
        result = check_trailing_stop(
            settings=settings,
            pnl_pct=-5.0,
            peak_pnl_pct=35.0,
        )
        assert result == "trailing_stop"
