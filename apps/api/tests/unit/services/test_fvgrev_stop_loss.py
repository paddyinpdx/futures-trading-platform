"""
Unit tests for FVGREV entry logic (pure functions).

Tests cover:
- calculate_fvgrev_entry: Pure function for entry/stop calculation
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")


class TestCalculateFvgrevEntry:
    """Test the pure entry calculation function."""

    def test_case_a_bullish_delta_within_profile_stop(self):
        """Case A: extreme within profile stop -> immediate entry, profile-based stop."""
        from services.trading._entry_logic import calculate_fvgrev_entry

        result = calculate_fvgrev_entry(
            alert_entry=6912.0,
            cancel_pending_price=6905.0,  # 7 pts away
            profile_stop_points=10.0,
            direction="bullish",
        )
        assert result.entry_type == "immediate"
        assert result.entry_price == 6912.0
        assert result.stop_price == 6902.0  # entry - profile_stop
        assert result.limit_price is None

    def test_case_a_bearish_delta_within_profile_stop(self):
        """Case A bearish: immediate entry, stop above entry."""
        from services.trading._entry_logic import calculate_fvgrev_entry

        result = calculate_fvgrev_entry(
            alert_entry=6088.0,
            cancel_pending_price=6095.0,  # 7 pts away
            profile_stop_points=10.0,
            direction="bearish",
        )
        assert result.entry_type == "immediate"
        assert result.entry_price == 6088.0
        assert result.stop_price == 6098.0  # entry + profile_stop
        assert result.limit_price is None

    def test_case_b_bullish_delta_exceeds_profile_stop(self):
        """Case B: extreme too far -> limit order, stop at extreme."""
        from services.trading._entry_logic import calculate_fvgrev_entry

        result = calculate_fvgrev_entry(
            alert_entry=6920.0,
            cancel_pending_price=6905.0,  # 15 pts away > 10 pt stop
            profile_stop_points=10.0,
            direction="bullish",
        )
        assert result.entry_type == "limit"
        assert result.limit_price == 6915.0  # extreme + profile_stop
        assert result.entry_price == 6915.0
        assert result.stop_price == 6905.0  # at the extreme

    def test_case_b_bearish_delta_exceeds_profile_stop(self):
        """Case B bearish: limit order closer to zone, stop at extreme."""
        from services.trading._entry_logic import calculate_fvgrev_entry

        result = calculate_fvgrev_entry(
            alert_entry=6080.0,
            cancel_pending_price=6095.0,  # 15 pts away > 10 pt stop
            profile_stop_points=10.0,
            direction="bearish",
        )
        assert result.entry_type == "limit"
        assert result.limit_price == 6085.0  # extreme - profile_stop
        assert result.entry_price == 6085.0
        assert result.stop_price == 6095.0  # at the extreme

    def test_exact_boundary_uses_case_a(self):
        """When delta == profile stop, should be Case A (immediate)."""
        from services.trading._entry_logic import calculate_fvgrev_entry

        result = calculate_fvgrev_entry(
            alert_entry=6910.0,
            cancel_pending_price=6900.0,  # exactly 10 pts
            profile_stop_points=10.0,
            direction="bullish",
        )
        assert result.entry_type == "immediate"

    def test_direction_aliases(self):
        """Accepts 'long'/'short' as well as 'bullish'/'bearish'."""
        from services.trading._entry_logic import calculate_fvgrev_entry

        long_result = calculate_fvgrev_entry(6912.0, 6905.0, 10.0, "long")
        bullish_result = calculate_fvgrev_entry(6912.0, 6905.0, 10.0, "bullish")
        assert long_result == bullish_result

        short_result = calculate_fvgrev_entry(6088.0, 6095.0, 10.0, "short")
        bearish_result = calculate_fvgrev_entry(6088.0, 6095.0, 10.0, "bearish")
        assert short_result == bearish_result
