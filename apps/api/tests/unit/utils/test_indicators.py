"""
Unit tests for utils/indicators.py - pure indicator calculation functions.

Tests cover:
- parse_timeframe_minutes: timeframe string parsing
- build_candles_from_ticks: tick aggregation into candles
- compute_ema: EMA calculation with known values
"""

from datetime import datetime, timedelta

import pytest

from constants.market import ET_TZ
from utils.indicators import build_candles_from_ticks, compute_ema, parse_timeframe_minutes

ET = ET_TZ


# =============================================================================
# Test: parse_timeframe_minutes
# =============================================================================


class TestParseTimeframeMinutes:
    def test_minutes(self):
        assert parse_timeframe_minutes("5m") == 5
        assert parse_timeframe_minutes("1m") == 1
        assert parse_timeframe_minutes("15m") == 15
        assert parse_timeframe_minutes("30m") == 30

    def test_hours(self):
        assert parse_timeframe_minutes("1h") == 60
        assert parse_timeframe_minutes("4h") == 240

    def test_case_insensitive_suffix(self):
        assert parse_timeframe_minutes("5M") == 5
        assert parse_timeframe_minutes("1H") == 60

    def test_empty_string_raises(self):
        with pytest.raises(ValueError, match="Empty timeframe"):
            parse_timeframe_minutes("")

    def test_invalid_format_raises(self):
        with pytest.raises(ValueError, match="Invalid timeframe"):
            parse_timeframe_minutes("abcm")

    def test_unknown_suffix_raises(self):
        with pytest.raises(ValueError, match="Unknown timeframe suffix"):
            parse_timeframe_minutes("5d")

    def test_zero_value_raises(self):
        with pytest.raises(ValueError, match="positive"):
            parse_timeframe_minutes("0m")

    def test_negative_value_raises(self):
        with pytest.raises(ValueError, match="positive"):
            parse_timeframe_minutes("-1m")


# =============================================================================
# Test: build_candles_from_ticks
# =============================================================================


class TestBuildCandlesFromTicks:
    def _make_ticks(
        self, base_time: datetime, count: int, interval_seconds: int = 5
    ) -> list[tuple[datetime, float]]:
        """Generate evenly-spaced ticks."""
        return [
            (base_time + timedelta(seconds=i * interval_seconds), 6000.0 + i * 0.25)
            for i in range(count)
        ]

    def test_empty_ticks(self):
        assert build_candles_from_ticks([], 5) == []

    def test_zero_interval(self):
        ticks = [(datetime(2026, 1, 23, 10, 0, 0), 100.0)]
        assert build_candles_from_ticks(ticks, 0) == []

    def test_single_tick_produces_one_candle(self):
        base = ET.localize(datetime(2026, 1, 23, 10, 0, 0))
        ticks = [(base, 6000.0)]
        candles = build_candles_from_ticks(ticks, 5)

        assert len(candles) == 1
        bar_close_time, close = candles[0]
        # 10:00 belongs to the 10:00-10:05 bucket, close time = 10:05
        assert bar_close_time == ET.localize(datetime(2026, 1, 23, 10, 5, 0))
        assert close == 6000.0

    def test_multiple_ticks_in_same_candle_use_last(self):
        base = ET.localize(datetime(2026, 1, 23, 10, 0, 0))
        ticks = [
            (base, 6000.0),
            (base + timedelta(seconds=30), 6001.0),
            (base + timedelta(minutes=2), 6002.0),
            (base + timedelta(minutes=4, seconds=59), 6003.0),
        ]
        candles = build_candles_from_ticks(ticks, 5)

        assert len(candles) == 1
        _, close = candles[0]
        assert close == 6003.0  # Last tick in the 5m bucket

    def test_ticks_spanning_multiple_candles(self):
        base = ET.localize(datetime(2026, 1, 23, 10, 0, 0))
        ticks = [
            (base, 6000.0),  # 10:00 → bucket 10:00-10:05
            (base + timedelta(minutes=3), 6001.0),  # 10:03 → same bucket
            (base + timedelta(minutes=5), 6002.0),  # 10:05 → bucket 10:05-10:10
            (base + timedelta(minutes=7), 6003.0),  # 10:07 → same bucket
            (base + timedelta(minutes=10), 6004.0),  # 10:10 → bucket 10:10-10:15
        ]
        candles = build_candles_from_ticks(ticks, 5)

        assert len(candles) == 3
        assert candles[0][1] == 6001.0  # Close of 10:00-10:05
        assert candles[1][1] == 6003.0  # Close of 10:05-10:10
        assert candles[2][1] == 6004.0  # Close of 10:10-10:15

    def test_candles_sorted_by_time(self):
        base = ET.localize(datetime(2026, 1, 23, 10, 0, 0))
        # Ticks already sorted, but verify output order
        ticks = self._make_ticks(base, 120, interval_seconds=5)  # 10 minutes of 5s ticks
        candles = build_candles_from_ticks(ticks, 5)

        times = [t for t, _ in candles]
        assert times == sorted(times)

    def test_1h_candles(self):
        base = ET.localize(datetime(2026, 1, 23, 10, 0, 0))
        ticks = [
            (base, 6000.0),
            (base + timedelta(minutes=30), 6010.0),
            (base + timedelta(minutes=59), 6020.0),  # Still in 10:00-11:00
            (base + timedelta(minutes=60), 6030.0),  # 11:00-12:00 bucket
        ]
        candles = build_candles_from_ticks(ticks, 60)

        assert len(candles) == 2
        assert candles[0][1] == 6020.0  # Close of 10:00 hour
        assert candles[1][1] == 6030.0  # Close of 11:00 hour


# =============================================================================
# Test: compute_ema
# =============================================================================


class TestComputeEma:
    def test_empty_closes(self):
        assert compute_ema([], 8) == []

    def test_zero_period(self):
        assert compute_ema([100.0], 0) == []

    def test_insufficient_data(self):
        """When fewer closes than period, all values are None."""
        result = compute_ema([100.0, 101.0, 102.0], period=5)
        assert len(result) == 3
        assert all(v is None for v in result)

    def test_exact_period_count(self):
        """When closes == period, only last value is computed (SMA)."""
        closes = [100.0, 102.0, 104.0, 106.0, 108.0]
        result = compute_ema(closes, period=5)

        assert len(result) == 5
        assert all(v is None for v in result[:4])
        # SMA of [100, 102, 104, 106, 108] = 104
        assert result[4] == pytest.approx(104.0)

    def test_known_ema_values(self):
        """Verify EMA calculation against known values.

        Using period=3 for easy manual verification:
        - Closes: [10, 11, 12, 13, 14]
        - SMA(3) at index 2: (10 + 11 + 12) / 3 = 11.0
        - k = 2 / (3 + 1) = 0.5
        - EMA[3] = 13 * 0.5 + 11.0 * 0.5 = 12.0
        - EMA[4] = 14 * 0.5 + 12.0 * 0.5 = 13.0
        """
        closes = [10.0, 11.0, 12.0, 13.0, 14.0]
        result = compute_ema(closes, period=3)

        assert result[0] is None
        assert result[1] is None
        assert result[2] == pytest.approx(11.0)  # SMA
        assert result[3] == pytest.approx(12.0)  # EMA
        assert result[4] == pytest.approx(13.0)  # EMA

    def test_ema_period_1_equals_close(self):
        """EMA with period 1 should equal the close price."""
        closes = [100.0, 105.0, 95.0, 110.0]
        result = compute_ema(closes, period=1)

        # k = 2/(1+1) = 1.0, so EMA = close * 1.0 + prev * 0.0 = close
        assert result[0] == pytest.approx(100.0)  # SMA of first 1 = 100
        assert result[1] == pytest.approx(105.0)
        assert result[2] == pytest.approx(95.0)
        assert result[3] == pytest.approx(110.0)

    def test_ema_smoothing_with_constant_prices(self):
        """EMA of constant prices should equal that constant."""
        closes = [50.0] * 20
        result = compute_ema(closes, period=8)

        # After the SMA, all EMA values should be 50.0
        for val in result[7:]:
            assert val == pytest.approx(50.0)

    def test_result_length_matches_input(self):
        closes = [float(i) for i in range(100)]
        result = compute_ema(closes, period=8)
        assert len(result) == 100

    def test_first_values_are_none(self):
        """First (period - 1) values must be None."""
        closes = [float(i) for i in range(20)]
        result = compute_ema(closes, period=8)

        for i in range(7):
            assert result[i] is None
        assert result[7] is not None  # SMA at index period-1
