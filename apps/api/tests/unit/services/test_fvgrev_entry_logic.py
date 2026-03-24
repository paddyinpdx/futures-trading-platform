"""Unit tests for FVGREV cascading Fibonacci retracement entry logic."""

import pytest

from services.trading._entry_logic import compute_fvgrev_entry


class TestComputeFVGRevEntry:
    """Tests for compute_fvgrev_entry()."""

    def test_immediate_entry_when_within_profile_stop(self):
        """When extreme delta <= profile stop, take trade immediately."""
        result = compute_fvgrev_entry(
            alert_entry=6912.0,
            cancel_pending_price=6905.0,
            profile_stop_points=10.0,
            direction="bullish",
        )
        assert result.entry_type == "immediate"
        assert result.entry_price == 6912.0
        assert result.stop_price == 6902.0  # entry - profile_stop
        assert result.limit_price is None
        assert result.retracement_level is None

    def test_immediate_entry_bearish(self):
        """Bearish immediate entry: stop above entry."""
        result = compute_fvgrev_entry(
            alert_entry=6905.0,
            cancel_pending_price=6912.0,
            profile_stop_points=10.0,
            direction="bearish",
        )
        assert result.entry_type == "immediate"
        assert result.stop_price == 6915.0  # entry + profile_stop

    def test_limit_at_618_fib_bullish(self):
        """Mar 23 scenario: bullish FVGREV, 98.75pt range, 60pt profile stop."""
        result = compute_fvgrev_entry(
            alert_entry=24403.75,
            cancel_pending_price=24305.0,
            profile_stop_points=60.0,
            direction="bullish",
            retracement_levels=[0.618, 0.786],
            stop_buffer_pts=15.0,
        )
        assert result.entry_type == "limit"
        assert result.retracement_level == 0.618

        # Verify limit price: 24403.75 - 0.618 * 98.75 = 24342.7375
        expected_limit = 24403.75 - 0.618 * 98.75
        assert result.limit_price == pytest.approx(expected_limit, abs=0.01)
        assert result.entry_price == pytest.approx(expected_limit, abs=0.01)

        # Stop at extreme - buffer: 24305 - 15 = 24290
        assert result.stop_price == pytest.approx(24290.0, abs=0.01)

        # Required stop should be within profile
        required_stop = abs(result.limit_price - result.stop_price)
        assert required_stop <= 60.0

    def test_limit_at_786_fib_when_618_too_far(self):
        """200pt range: 0.618 doesn't work, falls through to 0.786."""
        result = compute_fvgrev_entry(
            alert_entry=24500.0,
            cancel_pending_price=24300.0,  # 200pt range
            profile_stop_points=60.0,
            direction="bullish",
            retracement_levels=[0.618, 0.786],
            stop_buffer_pts=15.0,
        )
        assert result.entry_type == "limit"
        assert result.retracement_level == 0.786

        # 0.618 required: 0.382 * 200 + 15 = 91.4 > 60 (skip)
        # 0.786 required: 0.214 * 200 + 15 = 57.8 <= 60 (use)
        expected_limit = 24500.0 - 0.786 * 200.0
        assert result.limit_price == pytest.approx(expected_limit, abs=0.01)
        assert result.stop_price == pytest.approx(24285.0, abs=0.01)  # 24300 - 15

        required_stop = abs(result.limit_price - result.stop_price)
        assert required_stop <= 60.0

    def test_skip_when_no_fib_works(self):
        """250pt range: neither fib level fits within 60pt profile stop."""
        result = compute_fvgrev_entry(
            alert_entry=24550.0,
            cancel_pending_price=24300.0,  # 250pt range
            profile_stop_points=60.0,
            direction="bullish",
            retracement_levels=[0.618, 0.786],
            stop_buffer_pts=15.0,
        )
        assert result.entry_type == "skip"
        assert result.limit_price is None
        assert result.retracement_level is None

    def test_bearish_limit_order(self):
        """Bearish FVGREV limit order: price retraces UP toward extreme."""
        result = compute_fvgrev_entry(
            alert_entry=24300.0,
            cancel_pending_price=24400.0,  # Extreme is above for bearish
            profile_stop_points=60.0,
            direction="bearish",
            retracement_levels=[0.618, 0.786],
            stop_buffer_pts=15.0,
        )
        assert result.entry_type == "limit"
        assert result.retracement_level == 0.618

        # Limit: 24300 + 0.618 * 100 = 24361.8
        expected_limit = 24300.0 + 0.618 * 100.0
        assert result.limit_price == pytest.approx(expected_limit, abs=0.01)

        # Stop: 24400 + 15 = 24415 (above extreme for bearish)
        assert result.stop_price == pytest.approx(24415.0, abs=0.01)

        required_stop = abs(result.limit_price - result.stop_price)
        assert required_stop <= 60.0

    def test_exact_boundary_uses_immediate(self):
        """When range exactly equals profile stop, use immediate entry."""
        result = compute_fvgrev_entry(
            alert_entry=6060.0,
            cancel_pending_price=6000.0,
            profile_stop_points=60.0,
            direction="bullish",
        )
        assert result.entry_type == "immediate"

    def test_custom_retracement_levels(self):
        """Can pass custom fib levels."""
        result = compute_fvgrev_entry(
            alert_entry=24403.75,
            cancel_pending_price=24305.0,
            profile_stop_points=60.0,
            direction="bullish",
            retracement_levels=[0.5],  # Only try 50%
            stop_buffer_pts=15.0,
        )
        # 0.5 retrace: required = 0.5 * 98.75 + 15 = 64.375 > 60 → skip
        assert result.entry_type == "skip"

    def test_zero_buffer(self):
        """With zero buffer, stop is exactly at extreme."""
        result = compute_fvgrev_entry(
            alert_entry=24403.75,
            cancel_pending_price=24305.0,
            profile_stop_points=60.0,
            direction="bullish",
            retracement_levels=[0.618, 0.786],
            stop_buffer_pts=0.0,
        )
        assert result.entry_type == "limit"
        assert result.retracement_level == 0.618
        assert result.stop_price == 24305.0  # Exactly at extreme
