"""
Unit tests for exit rules module - EMA exit functions.

Tests EMA-based exit condition checking with the new state machine logic:
1. Trade opens on RIGHT side (or has reclaimed) → monitor for LOSS
2. Trade opens on WRONG side → monitor for RECLAIM
3. RECLAIM: price crosses to right side → start timer → held for X min → reclaimed
4. LOSS: price crosses loss_buffer past EMA to wrong side → exit

For longs: right side = above EMA, wrong side = below EMA
For shorts: right side = below EMA, wrong side = above EMA
"""

import pytest
from datetime import datetime, timedelta

# Skip if pydantic not installed (required by services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for exit_rules tests")

from schemas.trading_profiles import EMAExitSettings
from services.trading._exit_rules import check_ema_exit


class TestCheckEmaExitBasics:
    """Tests for check_ema_exit function basic behavior."""

    @pytest.fixture
    def ema_settings(self):
        """Standard EMA exit settings with buffer and reclaim window."""
        return EMAExitSettings(
            enabled=True,
            timeframe="5m",
            period=8,
            reclaim_minutes=10,
            loss_buffer_points=3.0,
        )

    def test_disabled_settings_no_action(self):
        """Disabled EMA settings should return no action."""
        disabled_settings = EMAExitSettings(enabled=False, timeframe="5m", period=8)
        result = check_ema_exit(
            settings=disabled_settings,
            direction="bullish",
            current_price=5995.0,
            ema_price=6000.0,
        )
        assert not result.should_exit
        assert not result.start_reclaim_window
        assert not result.reclaim_confirmed
        assert not result.reclaim_failed

    def test_none_settings_no_action(self):
        """None settings should return no action."""
        result = check_ema_exit(
            settings=None,
            direction="bullish",
            current_price=5995.0,
            ema_price=6000.0,
        )
        assert not result.should_exit

    def test_returns_no_action_when_ema_missing(self, ema_settings):
        """Should return no action when EMA price is None."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5995.0,
            ema_price=None,  # EMA not available
        )
        assert not result.should_exit

    def test_price_vs_ema_positive_when_above(self, ema_settings):
        """price_vs_ema should be positive when price is above EMA."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=6005.0,
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,  # Opened above EMA (has EMA)
        )
        assert result.price_vs_ema == 5.0  # 6005 - 6000

    def test_price_vs_ema_negative_when_below(self, ema_settings):
        """price_vs_ema should be negative when price is below EMA."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5995.0,
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,  # Opened above EMA (has EMA)
        )
        assert result.price_vs_ema == -5.0  # 5995 - 6000


class TestCheckEmaExitLongWithEma:
    """Tests for long trades that HAVE the EMA (opened on right side)."""

    @pytest.fixture
    def ema_settings(self):
        """EMA settings with 3pt loss buffer."""
        return EMAExitSettings(
            enabled=True,
            timeframe="5m",
            period=8,
            reclaim_minutes=10,
            loss_buffer_points=3.0,
        )

    def test_long_above_ema_no_exit(self, ema_settings):
        """Long trade above EMA should not exit."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=6005.0,  # 5 pts above EMA
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,  # Opened above EMA (has EMA)
        )
        assert not result.should_exit

    def test_long_at_ema_no_exit(self, ema_settings):
        """Long trade at EMA should not exit (needs to cross buffer)."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=6000.0,  # At EMA
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,  # Opened above EMA
        )
        assert not result.should_exit

    def test_long_slightly_below_ema_no_exit(self, ema_settings):
        """Long trade slightly below EMA should not exit (within buffer)."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5998.0,  # 2 pts below EMA (within 3pt buffer)
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,  # Opened above EMA
        )
        assert not result.should_exit

    def test_long_below_buffer_triggers_exit(self, ema_settings):
        """Long trade crossing loss buffer should trigger exit."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5996.0,  # 4 pts below EMA (beyond 3pt buffer)
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,  # Opened above EMA (has EMA)
        )
        assert result.should_exit

    def test_long_exactly_at_buffer_triggers_exit(self, ema_settings):
        """Long trade at exactly the loss buffer should trigger exit."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5997.0,  # Exactly 3 pts below EMA (at buffer)
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,  # Opened above EMA
        )
        assert result.should_exit

    def test_long_reclaimed_ema_monitors_for_loss(self, ema_settings):
        """Long trade that reclaimed EMA should monitor for loss."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5996.0,  # Below buffer
            ema_price=6000.0,
            entry_price=5995.0,  # Opened below EMA
            ema_at_open=6000.0,  # Was below EMA at open
            ema_reclaimed=True,  # But has reclaimed
        )
        assert result.should_exit  # Now monitors for loss since reclaimed


class TestCheckEmaExitLongNeedsReclaim:
    """Tests for long trades that NEED to reclaim the EMA (opened on wrong side)."""

    @pytest.fixture
    def ema_settings(self):
        """EMA settings with 10 minute reclaim window."""
        return EMAExitSettings(
            enabled=True,
            timeframe="5m",
            period=8,
            reclaim_minutes=10,
            loss_buffer_points=3.0,
        )

    @pytest.fixture
    def now(self):
        """Current time for tests."""
        return datetime(2026, 1, 22, 10, 0, 0)

    def test_long_opened_below_needs_reclaim(self, ema_settings, now):
        """Long trade that opened below EMA should need to reclaim."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5995.0,  # Still below EMA
            ema_price=6000.0,
            entry_price=5998.0,  # Opened below EMA
            ema_at_open=6000.0,  # EMA was at 6000 (entry < ema_at_open)
            ema_reclaimed=False,
            ema_reclaim_start=None,
            current_time=now,
        )
        # Should not exit (needs to reclaim, not monitoring for loss yet)
        assert not result.should_exit
        # Should not start reclaim window (price still on wrong side)
        assert not result.start_reclaim_window

    def test_long_crosses_above_starts_reclaim_window(self, ema_settings, now):
        """Long trade crossing above EMA should start reclaim window."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=6002.0,  # Crossed above EMA
            ema_price=6000.0,
            entry_price=5998.0,  # Opened below EMA
            ema_at_open=6000.0,  # Entry was below EMA
            ema_reclaimed=False,
            ema_reclaim_start=None,  # No window started yet
            current_time=now,
        )
        assert not result.should_exit
        assert result.start_reclaim_window  # Should start window

    def test_long_held_above_confirms_reclaim(self, ema_settings, now):
        """Long trade held above EMA for reclaim_minutes should confirm reclaim."""
        reclaim_start = now - timedelta(minutes=11)  # Started 11 min ago
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=6002.0,  # Still above EMA
            ema_price=6000.0,
            entry_price=5998.0,
            ema_at_open=6000.0,
            ema_reclaimed=False,
            ema_reclaim_start=reclaim_start,  # Window started
            current_time=now,
        )
        assert not result.should_exit
        assert result.reclaim_confirmed  # Held long enough

    def test_long_drops_back_fails_reclaim(self, ema_settings, now):
        """Long trade dropping back below EMA during reclaim window should fail."""
        reclaim_start = now - timedelta(minutes=5)  # In reclaim window
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5998.0,  # Dropped back below EMA
            ema_price=6000.0,
            entry_price=5998.0,
            ema_at_open=6000.0,
            ema_reclaimed=False,
            ema_reclaim_start=reclaim_start,  # Was trying to reclaim
            current_time=now,
        )
        assert not result.should_exit
        assert result.reclaim_failed  # Failed to hold right side


class TestCheckEmaExitShortWithEma:
    """Tests for short trades that HAVE the EMA (opened on right side = below)."""

    @pytest.fixture
    def ema_settings(self):
        """EMA settings with 3pt loss buffer."""
        return EMAExitSettings(
            enabled=True,
            timeframe="5m",
            period=8,
            reclaim_minutes=10,
            loss_buffer_points=3.0,
        )

    def test_short_below_ema_no_exit(self, ema_settings):
        """Short trade below EMA should not exit."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=5995.0,  # 5 pts below EMA (right side for short)
            ema_price=6000.0,
            entry_price=5998.0,  # Opened below EMA
            ema_at_open=6002.0,  # EMA was above entry (entry < ema_at_open)
        )
        assert not result.should_exit

    def test_short_at_ema_no_exit(self, ema_settings):
        """Short trade at EMA should not exit (needs to cross buffer)."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=6000.0,  # At EMA
            ema_price=6000.0,
            entry_price=5998.0,
            ema_at_open=6002.0,
        )
        assert not result.should_exit

    def test_short_slightly_above_ema_no_exit(self, ema_settings):
        """Short trade slightly above EMA should not exit (within buffer)."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=6002.0,  # 2 pts above EMA (within 3pt buffer)
            ema_price=6000.0,
            entry_price=5998.0,
            ema_at_open=6002.0,
        )
        assert not result.should_exit

    def test_short_above_buffer_triggers_exit(self, ema_settings):
        """Short trade crossing loss buffer should trigger exit."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=6004.0,  # 4 pts above EMA (beyond 3pt buffer)
            ema_price=6000.0,
            entry_price=5998.0,
            ema_at_open=6002.0,  # Opened below EMA (has EMA for short)
        )
        assert result.should_exit


class TestCheckEmaExitShortNeedsReclaim:
    """Tests for short trades that NEED to reclaim the EMA (opened on wrong side = above)."""

    @pytest.fixture
    def ema_settings(self):
        """EMA settings with 10 minute reclaim window."""
        return EMAExitSettings(
            enabled=True,
            timeframe="5m",
            period=8,
            reclaim_minutes=10,
            loss_buffer_points=3.0,
        )

    @pytest.fixture
    def now(self):
        """Current time for tests."""
        return datetime(2026, 1, 22, 10, 0, 0)

    def test_short_opened_above_needs_reclaim(self, ema_settings, now):
        """Short trade that opened above EMA should need to reclaim."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=6005.0,  # Still above EMA
            ema_price=6000.0,
            entry_price=6002.0,  # Opened above EMA
            ema_at_open=5998.0,  # EMA was below entry (entry > ema_at_open)
            ema_reclaimed=False,
            ema_reclaim_start=None,
            current_time=now,
        )
        assert not result.should_exit

    def test_short_crosses_below_starts_reclaim_window(self, ema_settings, now):
        """Short trade crossing below EMA should start reclaim window."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=5998.0,  # Crossed below EMA
            ema_price=6000.0,
            entry_price=6002.0,  # Opened above EMA
            ema_at_open=5998.0,  # Entry was above EMA
            ema_reclaimed=False,
            ema_reclaim_start=None,
            current_time=now,
        )
        assert not result.should_exit
        assert result.start_reclaim_window

    def test_short_held_below_confirms_reclaim(self, ema_settings, now):
        """Short trade held below EMA for reclaim_minutes should confirm reclaim."""
        reclaim_start = now - timedelta(minutes=11)
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=5998.0,  # Still below EMA
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,
            ema_reclaimed=False,
            ema_reclaim_start=reclaim_start,
            current_time=now,
        )
        assert not result.should_exit
        assert result.reclaim_confirmed


class TestCheckEmaExitAtExactEma:
    """Tests for price exactly at the EMA level (boundary between right/wrong side)."""

    @pytest.fixture
    def ema_settings(self):
        """EMA settings with 3pt loss buffer."""
        return EMAExitSettings(
            enabled=True,
            timeframe="5m",
            period=8,
            reclaim_minutes=10,
            loss_buffer_points=3.0,
        )

    @pytest.fixture
    def now(self):
        return datetime(2026, 1, 22, 10, 0, 0)

    def test_long_at_exact_ema_is_right_side(self, ema_settings):
        """Long trade at exactly the EMA should be considered on right side (above = right)."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=6000.0,  # Exactly at EMA
            ema_price=6000.0,
            entry_price=5998.0,  # Opened below EMA (needs reclaim)
            ema_at_open=6000.0,
            ema_reclaimed=False,
            ema_reclaim_start=None,
            current_time=datetime(2026, 1, 22, 10, 0, 0),
        )
        # At EMA should be "right side" for longs (>= 0), so start reclaim window
        assert not result.should_exit
        assert result.start_reclaim_window

    def test_short_at_exact_ema_is_right_side(self, ema_settings):
        """Short trade at exactly the EMA should be considered on right side (below = right)."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=6000.0,  # Exactly at EMA
            ema_price=6000.0,
            entry_price=6002.0,  # Opened above EMA (needs reclaim)
            ema_at_open=5998.0,
            ema_reclaimed=False,
            ema_reclaim_start=None,
            current_time=datetime(2026, 1, 22, 10, 0, 0),
        )
        # At EMA should be "right side" for shorts (<= 0), so start reclaim window
        assert not result.should_exit
        assert result.start_reclaim_window

    def test_long_entry_at_exact_ema_has_ema(self, ema_settings):
        """Long trade that entered at exactly the EMA level should be considered as having the EMA."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5996.0,  # Below buffer (would exit if ema_held)
            ema_price=6000.0,
            entry_price=6000.0,  # Entered exactly at EMA
            ema_at_open=6000.0,  # EMA was at same price as entry
        )
        # entry_price >= ema_at_open → ema_held=True → should exit (below buffer)
        assert result.should_exit

    def test_short_entry_at_exact_ema_has_ema(self, ema_settings):
        """Short trade that entered at exactly the EMA level should be considered as having the EMA."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=6004.0,  # Above buffer (would exit if ema_held)
            ema_price=6000.0,
            entry_price=6000.0,  # Entered exactly at EMA
            ema_at_open=6000.0,  # EMA was at same price as entry
        )
        # entry_price <= ema_at_open → ema_held=True → should exit (above buffer)
        assert result.should_exit

    def test_long_at_exact_ema_during_reclaim_does_not_fail(self, ema_settings, now):
        """Long trade at exactly EMA during reclaim window should not fail reclaim."""
        reclaim_start = now - timedelta(minutes=5)
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=6000.0,  # Exactly at EMA (price_vs_ema == 0)
            ema_price=6000.0,
            entry_price=5998.0,
            ema_at_open=6000.0,
            ema_reclaimed=False,
            ema_reclaim_start=reclaim_start,
            current_time=now,
        )
        # At EMA is right side for longs (>= 0), so reclaim continues (not failed)
        assert not result.reclaim_failed
        assert not result.should_exit

    def test_short_at_exact_ema_during_reclaim_does_not_fail(self, ema_settings, now):
        """Short trade at exactly EMA during reclaim window should not fail reclaim."""
        reclaim_start = now - timedelta(minutes=5)
        result = check_ema_exit(
            settings=ema_settings,
            direction="bearish",
            current_price=6000.0,  # Exactly at EMA (price_vs_ema == 0)
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,
            ema_reclaimed=False,
            ema_reclaim_start=reclaim_start,
            current_time=now,
        )
        # At EMA is right side for shorts (<= 0), so reclaim continues (not failed)
        assert not result.reclaim_failed
        assert not result.should_exit


class TestCheckEmaExitEdgeCases:
    """Edge case tests for check_ema_exit."""

    @pytest.fixture
    def ema_settings(self):
        """Standard EMA settings."""
        return EMAExitSettings(
            enabled=True,
            timeframe="5m",
            period=8,
            reclaim_minutes=10,
            loss_buffer_points=3.0,
        )

    def test_zero_reclaim_minutes_behaves_normally(self):
        """Zero reclaim minutes means immediate reclaim confirmation."""
        settings = EMAExitSettings(
            enabled=True,
            timeframe="5m",
            period=8,
            reclaim_minutes=0,  # Immediate
            loss_buffer_points=3.0,
        )
        now = datetime(2026, 1, 22, 10, 0, 0)
        reclaim_start = now - timedelta(seconds=1)  # Just started

        result = check_ema_exit(
            settings=settings,
            direction="bullish",
            current_price=6002.0,  # Above EMA
            ema_price=6000.0,
            entry_price=5998.0,  # Opened below
            ema_at_open=6000.0,
            ema_reclaimed=False,
            ema_reclaim_start=reclaim_start,
            current_time=now,
        )
        # With 0 reclaim_minutes, any time >= 0 should confirm
        assert result.reclaim_confirmed

    def test_handles_large_deviation(self, ema_settings):
        """Should handle large price deviation from EMA."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5900.0,  # 100 pts below EMA
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=5998.0,  # Had EMA
        )
        assert result.should_exit
        assert result.price_vs_ema == -100.0

    def test_no_ema_at_open_uses_reclaimed_flag(self, ema_settings):
        """Without ema_at_open, should use ema_reclaimed flag."""
        result = check_ema_exit(
            settings=ema_settings,
            direction="bullish",
            current_price=5996.0,  # Below buffer
            ema_price=6000.0,
            entry_price=6002.0,
            ema_at_open=None,  # No ema_at_open stored
            ema_reclaimed=True,  # But marked as reclaimed
        )
        # Should treat as having EMA (because reclaimed=True) and exit on loss
        assert result.should_exit
