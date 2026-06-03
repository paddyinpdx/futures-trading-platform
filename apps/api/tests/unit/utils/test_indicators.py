"""
Unit tests for utils/indicators.py - pure indicator calculation functions.

Tests cover:
- parse_timeframe_minutes: timeframe string parsing
- build_candles_from_ticks: tick aggregation into candles
- compute_ema: EMA calculation with known values
- compute_atr: ATR calculation with Wilder's smoothing
"""

from datetime import datetime, timedelta

import pytest

from constants.market import ET_TZ
from utils.indicators import (
    build_candles_from_ticks,
    build_candles_ohlc_from_ticks,
    compute_atr,
    compute_conviction_fading_detailed,
    compute_ema,
    compute_vwap,
    compute_vwap_2d,
    compute_vwap_bands,
    evaluate_wick,
    get_vwap_anchor_resets,
    parse_timeframe_minutes,
)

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


# =============================================================================
# Test: get_vwap_anchor_resets
# =============================================================================


class TestGetVwapAnchorResets:
    def test_daily_anchors_at_21_pst(self):
        """Daily VWAP anchors at 21:00 PST (midnight ET)."""
        import pytz

        pacific = pytz.timezone("US/Pacific")
        start = pacific.localize(datetime(2026, 2, 10, 6, 0, 0))
        end = pacific.localize(datetime(2026, 2, 10, 13, 0, 0))

        resets = get_vwap_anchor_resets(start, end, "d")

        # Should include resets at 21:00 PST on days leading up to and including start
        assert len(resets) > 0
        for r in resets:
            assert r.hour == 21
            assert r.minute == 0

    def test_daily_alt_anchors_at_15_pst(self):
        """Daily alt VWAP anchors at 15:00 PST (Globex open)."""
        import pytz

        pacific = pytz.timezone("US/Pacific")
        start = pacific.localize(datetime(2026, 2, 10, 6, 0, 0))
        end = pacific.localize(datetime(2026, 2, 10, 13, 0, 0))

        resets = get_vwap_anchor_resets(start, end, "dalt")

        assert len(resets) > 0
        for r in resets:
            assert r.hour == 15
            assert r.minute == 0

    def test_2d_anchor_type_raises(self):
        """2d anchor type is no longer valid — use compute_vwap_2d with dalt resets."""
        import pytz

        pacific = pytz.timezone("US/Pacific")
        start = pacific.localize(datetime(2026, 2, 8, 6, 0, 0))
        end = pacific.localize(datetime(2026, 2, 12, 13, 0, 0))

        with pytest.raises(ValueError, match="Unknown VWAP anchor type"):
            get_vwap_anchor_resets(start, end, "2d")

    def test_weekly_anchors_on_sundays_at_15_pst(self):
        """Weekly VWAP anchors at 15:00 PST on Sundays only."""
        import pytz

        pacific = pytz.timezone("US/Pacific")
        # Mon Feb 9 to Fri Feb 13 — should find Sunday Feb 8 reset
        start = pacific.localize(datetime(2026, 2, 9, 6, 0, 0))
        end = pacific.localize(datetime(2026, 2, 13, 13, 0, 0))

        resets = get_vwap_anchor_resets(start, end, "w")

        assert len(resets) > 0
        for r in resets:
            assert r.hour == 15
            assert r.minute == 0
            assert r.weekday() == 6  # Sunday

    def test_weekly_anchor_spans_two_weeks(self):
        """Two-week range should produce two Sunday resets."""
        import pytz

        pacific = pytz.timezone("US/Pacific")
        # Sun Feb 8 through Sat Feb 21 — should find resets on Feb 8 and Feb 15
        start = pacific.localize(datetime(2026, 2, 8, 16, 0, 0))  # After Sunday reset
        end = pacific.localize(datetime(2026, 2, 21, 13, 0, 0))

        resets = get_vwap_anchor_resets(start, end, "w")

        sundays = [r for r in resets]
        assert len(sundays) >= 2
        # Verify they're a week apart
        assert (sundays[1].date() - sundays[0].date()).days == 7

    def test_unknown_anchor_type_raises(self):
        import pytz

        pacific = pytz.timezone("US/Pacific")
        start = pacific.localize(datetime(2026, 2, 10, 6, 0, 0))
        end = pacific.localize(datetime(2026, 2, 10, 13, 0, 0))

        with pytest.raises(ValueError, match="Unknown VWAP anchor type"):
            get_vwap_anchor_resets(start, end, "weekly")


# =============================================================================
# Test: compute_vwap
# =============================================================================


class TestComputeVwap:
    def _make_bars(
        self, base_time: datetime, prices: list[float], volumes: list[int]
    ) -> list[tuple[datetime, float, int]]:
        """Create bars from prices and volumes starting at base_time, 5s apart."""
        return [
            (base_time + timedelta(seconds=i * 5), p, v)
            for i, (p, v) in enumerate(zip(prices, volumes, strict=True))
        ]

    def test_empty_bars(self):
        assert compute_vwap([], []) == []

    def test_single_bar(self):
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = [(base, 6000.0, 100)]

        result = compute_vwap(bars, [])

        assert len(result) == 1
        assert result[0][1] == pytest.approx(6000.0)

    def test_equal_volume_is_simple_average(self):
        """With equal volumes, VWAP = simple average of prices."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = self._make_bars(base, [100.0, 102.0, 104.0], [10, 10, 10])

        result = compute_vwap(bars, [])

        # SUM(p*v)/SUM(v) = (100*10 + 102*10 + 104*10) / 30 = 3060/30 = 102
        assert len(result) == 3
        assert result[-1][1] == pytest.approx(102.0)

    def test_volume_weighted(self):
        """Higher volume bar should pull VWAP toward its price."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        # Bar 1: price 100, volume 10. Bar 2: price 200, volume 90.
        bars = self._make_bars(base, [100.0, 200.0], [10, 90])

        result = compute_vwap(bars, [])

        # SUM(p*v)/SUM(v) = (100*10 + 200*90) / 100 = 19000/100 = 190
        assert result[-1][1] == pytest.approx(190.0)

    def test_zero_volume_bars_skipped(self):
        """Bars with zero volume are skipped."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = [
            (base, 100.0, 10),
            (base + timedelta(seconds=5), 200.0, 0),  # skipped
            (base + timedelta(seconds=10), 150.0, 10),
        ]

        result = compute_vwap(bars, [])

        # Only bars 1 and 3: (100*10 + 150*10) / 20 = 2500/20 = 125
        assert len(result) == 2
        assert result[-1][1] == pytest.approx(125.0)

    def test_anchor_reset_restarts_accumulation(self):
        """VWAP resets at anchor points."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        reset_time = base + timedelta(seconds=10)

        bars = [
            (base, 100.0, 10),
            (base + timedelta(seconds=5), 110.0, 10),
            # Reset happens at +10s
            (base + timedelta(seconds=10), 200.0, 10),
            (base + timedelta(seconds=15), 210.0, 10),
        ]

        result = compute_vwap(bars, [reset_time])

        # Before reset: VWAP = (100*10 + 110*10) / 20 = 105
        assert result[1][1] == pytest.approx(105.0)
        # After reset: VWAP = (200*10 + 210*10) / 20 = 205
        assert result[3][1] == pytest.approx(205.0)

    def test_constant_price_returns_that_price(self):
        """VWAP of constant price = that price regardless of volume."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = self._make_bars(base, [50.0] * 10, [v * 100 for v in range(1, 11)])

        result = compute_vwap(bars, [])

        for _, vwap in result:
            assert vwap == pytest.approx(50.0)


# =============================================================================
# Test: compute_vwap_bands
# =============================================================================


class TestComputeVwapBands:
    def test_empty_bars(self):
        result = compute_vwap_bands([], [])
        assert result == {1.0: [], 2.0: [], 3.0: []}

    def test_constant_price_zero_stddev(self):
        """With constant prices, std dev = 0, so bands = VWAP."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = [(base + timedelta(seconds=i * 5), 100.0, 10) for i in range(5)]

        result = compute_vwap_bands(bars, [], multipliers=[1.0])

        assert len(result[1.0]) == 5
        for _ts, upper, lower in result[1.0]:
            # VWAP = 100, stddev = 0 → upper = lower = 100
            assert upper == pytest.approx(100.0)
            assert lower == pytest.approx(100.0)

    def test_bands_symmetric_around_vwap(self):
        """Upper and lower bands are symmetric around VWAP."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = [
            (base, 100.0, 50),
            (base + timedelta(seconds=5), 110.0, 50),
        ]

        result = compute_vwap_bands(bars, [], multipliers=[1.0])

        # After bar 2: VWAP = 105, check symmetry
        last = result[1.0][-1]
        ts, upper, lower = last
        vwap = (upper + lower) / 2
        assert vwap == pytest.approx(105.0)
        assert (upper - vwap) == pytest.approx(vwap - lower)

    def test_higher_multiplier_wider_bands(self):
        """3x band is wider than 1x band."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = [
            (base, 100.0, 50),
            (base + timedelta(seconds=5), 110.0, 50),
            (base + timedelta(seconds=10), 95.0, 50),
        ]

        result = compute_vwap_bands(bars, [], multipliers=[1.0, 3.0])

        last_1x = result[1.0][-1]
        last_3x = result[3.0][-1]

        width_1x = last_1x[1] - last_1x[2]
        width_3x = last_3x[1] - last_3x[2]

        assert width_3x > width_1x
        assert width_3x == pytest.approx(width_1x * 3, rel=1e-6)


# =============================================================================
# Test: compute_vwap_2d (rolling 2-session VWAP)
# =============================================================================


class TestComputeVwap2d:
    def _make_bars(
        self, base_time: datetime, prices: list[float], volumes: list[int]
    ) -> list[tuple[datetime, float, int]]:
        """Create bars from prices and volumes starting at base_time, 5s apart."""
        return [
            (base_time + timedelta(seconds=i * 5), p, v)
            for i, (p, v) in enumerate(zip(prices, volumes, strict=True))
        ]

    def test_empty_bars(self):
        assert compute_vwap_2d([], []) == []

    def test_first_session_no_previous(self):
        """First session with no previous data — VWAP = current session only."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = self._make_bars(base, [100.0, 110.0], [10, 10])

        result = compute_vwap_2d(bars, [])

        # No resets → just cumulative VWAP like regular compute_vwap
        assert len(result) == 2
        assert result[-1][1] == pytest.approx(105.0)

    def test_two_sessions_combined(self):
        """Two sessions — VWAP combines both."""
        import pytz

        pacific = pytz.timezone("US/Pacific")
        # Session 1: starts at reset1
        reset1 = pacific.localize(datetime(2026, 2, 9, 15, 0, 0))  # Mon 15:00 PST
        reset2 = pacific.localize(datetime(2026, 2, 10, 15, 0, 0))  # Tue 15:00 PST

        # Session 1 bars (after reset1)
        s1_base = reset1 + timedelta(hours=1)
        # Session 2 bars (after reset2)
        s2_base = reset2 + timedelta(hours=1)

        bars = [
            (s1_base, 100.0, 10),
            (s1_base + timedelta(seconds=5), 110.0, 10),
            # Session 2
            (s2_base, 200.0, 10),
            (s2_base + timedelta(seconds=5), 210.0, 10),
        ]

        result = compute_vwap_2d(bars, [reset1, reset2])

        # After reset2: previous=(100*10+110*10, 20), current accumulating
        # Bar 3 (200,10): curr_pv=2000, curr_v=10, prev_pv=2100, prev_v=20
        # VWAP = (2000 + 2100) / (10 + 20) = 4100/30 ≈ 136.667
        assert result[2][1] == pytest.approx(4100.0 / 30)
        # Bar 4 (210,10): curr_pv=4100, curr_v=20, prev_pv=2100, prev_v=20
        # VWAP = (4100 + 2100) / (20 + 20) = 6200/40 = 155.0
        assert result[3][1] == pytest.approx(155.0)

    def test_rolling_drops_oldest_session(self):
        """Three sessions — 3rd session drops 1st session data."""
        import pytz

        pacific = pytz.timezone("US/Pacific")
        reset1 = pacific.localize(datetime(2026, 2, 9, 15, 0, 0))
        reset2 = pacific.localize(datetime(2026, 2, 10, 15, 0, 0))
        reset3 = pacific.localize(datetime(2026, 2, 11, 15, 0, 0))

        s1_base = reset1 + timedelta(hours=1)
        s2_base = reset2 + timedelta(hours=1)
        s3_base = reset3 + timedelta(hours=1)

        bars = [
            # Session 1: price 100
            (s1_base, 100.0, 10),
            # Session 2: price 200
            (s2_base, 200.0, 10),
            # Session 3: price 300
            (s3_base, 300.0, 10),
        ]

        result = compute_vwap_2d(bars, [reset1, reset2, reset3])

        # After reset3: prev=session2 (200*10), curr=session3 (300*10)
        # Session 1 data is gone
        # VWAP = (3000 + 2000) / (10 + 10) = 5000/20 = 250.0
        assert result[2][1] == pytest.approx(250.0)

    def test_weekend_gap_preserves_previous(self):
        """Weekend gap with no data — previous session preserved across empty resets."""
        import pytz

        pacific = pytz.timezone("US/Pacific")
        # Friday session
        reset_fri = pacific.localize(datetime(2026, 2, 6, 15, 0, 0))
        # Saturday + Sunday resets (no bars between them)
        reset_sat = pacific.localize(datetime(2026, 2, 7, 15, 0, 0))
        reset_sun = pacific.localize(datetime(2026, 2, 8, 15, 0, 0))
        # Monday session
        reset_mon = pacific.localize(datetime(2026, 2, 9, 15, 0, 0))

        fri_base = reset_fri + timedelta(hours=1)
        mon_base = reset_mon + timedelta(hours=1)

        bars = [
            # Friday bars
            (fri_base, 100.0, 10),
            (fri_base + timedelta(seconds=5), 110.0, 10),
            # No Saturday/Sunday bars
            # Monday bars
            (mon_base, 200.0, 10),
        ]

        result = compute_vwap_2d(bars, [reset_fri, reset_sat, reset_sun, reset_mon])

        # At Monday bar: reset_sat and reset_sun had curr_v=0, so Friday stays as prev
        # prev = Friday (100*10+110*10=2100, v=20), curr = Monday (200*10=2000, v=10)
        # VWAP = (2000 + 2100) / (10 + 20) = 4100/30 ≈ 136.667
        assert result[2][1] == pytest.approx(4100.0 / 30)

    def test_zero_volume_bars_skipped(self):
        """Bars with zero volume are ignored."""
        base = ET.localize(datetime(2026, 2, 10, 10, 0, 0))
        bars = [
            (base, 100.0, 10),
            (base + timedelta(seconds=5), 999.0, 0),  # skipped
            (base + timedelta(seconds=10), 200.0, 10),
        ]

        result = compute_vwap_2d(bars, [])

        assert len(result) == 2
        assert result[-1][1] == pytest.approx(150.0)


# =============================================================================
# Test: build_candles_ohlc_from_ticks
# =============================================================================


class TestBuildCandlesOhlcFromTicks:
    def test_empty_ticks(self):
        assert build_candles_ohlc_from_ticks([], 5) == []

    def test_single_tick(self):
        base = ET.localize(datetime(2026, 1, 23, 10, 0, 0))
        ticks = [(base, 6000.0)]
        candles = build_candles_ohlc_from_ticks(ticks, 5)

        assert len(candles) == 1
        t, o, h, l, c = candles[0]
        assert o == h == l == c == 6000.0

    def test_ohlc_tracked_correctly(self):
        base = ET.localize(datetime(2026, 1, 23, 10, 0, 0))
        ticks = [
            (base, 6000.0),  # open
            (base + timedelta(seconds=30), 6010.0),  # high
            (base + timedelta(minutes=2), 5990.0),  # low
            (base + timedelta(minutes=4, seconds=59), 6005.0),  # close
        ]
        candles = build_candles_ohlc_from_ticks(ticks, 5)

        assert len(candles) == 1
        _, o, h, l, c = candles[0]
        assert o == 6000.0
        assert h == 6010.0
        assert l == 5990.0
        assert c == 6005.0


# =============================================================================
# Test: compute_conviction_fading_detailed
# =============================================================================


class TestConvictionFadingDetailed:
    """Tests for conviction fading computation including ratio mode support."""

    def _make_oc_candles(
        self,
        count: int,
        bull_body: float = 2.0,
        bear_body: float = 2.0,
        bull_decay_start: int | None = None,
        bull_decay_factor: float = 0.5,
        bear_decay_start: int | None = None,
        bear_decay_factor: float = 0.5,
    ) -> list[tuple[datetime, float, float]]:
        """Create OC candles with controllable body sizes.

        Generates alternating bull/bear candles. Decay starts at specified index.
        """
        base = ET.localize(datetime(2026, 2, 10, 6, 30, 0))
        candles = []
        for i in range(count):
            bar_time = base + timedelta(minutes=i * 5)
            if i % 2 == 0:
                # Bull candle: close > open
                body = bull_body
                if bull_decay_start is not None and i >= bull_decay_start:
                    body = bull_body * bull_decay_factor
                candles.append((bar_time, 6000.0, 6000.0 + body))
            else:
                # Bear candle: open > close
                body = bear_body
                if bear_decay_start is not None and i >= bear_decay_start:
                    body = bear_body * bear_decay_factor
                candles.append((bar_time, 6000.0 + body, 6000.0))
        return candles

    def test_basic_fading(self):
        """Bear bodies shrink significantly → bear_fading=True."""
        # 20 candles, bear bodies decay at bar 10 to 30% of original → bear_fading
        candles = self._make_oc_candles(
            20, bear_body=5.0, bear_decay_start=10, bear_decay_factor=0.2
        )
        results = compute_conviction_fading_detailed(candles)

        last = results[-1]
        assert last.bear_fading is True
        assert last.bear_avg is not None

    def test_no_fading(self):
        """Stable bodies → no fading."""
        candles = self._make_oc_candles(20, bull_body=3.0, bear_body=3.0)
        results = compute_conviction_fading_detailed(candles)

        last = results[-1]
        assert last.bull_fading is False
        assert last.bear_fading is False

    def test_insufficient_data(self):
        """< min_bars → fading=False, ratios=None."""
        candles = self._make_oc_candles(5)
        results = compute_conviction_fading_detailed(candles)

        for r in results:
            assert r.bull_fading is False
            assert r.bear_fading is False
            assert r.bull_ratio is None
            assert r.bear_ratio is None

    def test_raw_averages_populated(self):
        """bull_avg and bear_avg are set when sufficient data."""
        candles = self._make_oc_candles(20, bull_body=4.0, bear_body=2.0)
        results = compute_conviction_fading_detailed(candles)

        last = results[-1]
        assert last.bull_avg is not None
        assert last.bear_avg is not None
        assert last.bull_avg > 0
        assert last.bear_avg > 0

    def test_normalize_by_range(self):
        """Normalization by range makes body measure range-independent."""
        base = ET.localize(datetime(2026, 2, 10, 6, 30, 0))
        # OHLC candles: (time, open, high, low, close)
        ohlc_candles: list[tuple[datetime, float, float, float, float]] = []
        for i in range(20):
            t = base + timedelta(minutes=i * 5)
            # Bull candle: body=5, range=10 → normalized=0.5
            ohlc_candles.append((t, 6000.0, 6010.0, 6000.0, 6005.0))

        results = compute_conviction_fading_detailed(ohlc_candles, normalize_by_range=True)
        last = results[-1]
        # With constant body/range ratio, averages should be stable
        assert last.bull_avg is not None
        assert last.bull_avg == pytest.approx(0.5, abs=0.01)

    def test_normalize_zero_range_doji(self):
        """Doji bar (open=close=high=low) → body=0."""
        base = ET.localize(datetime(2026, 2, 10, 6, 30, 0))
        ohlc_candles: list[tuple[datetime, float, float, float, float]] = []
        for i in range(20):
            t = base + timedelta(minutes=i * 5)
            # Doji: no range → body = 0
            ohlc_candles.append((t, 6000.0, 6000.0, 6000.0, 6000.0))

        results = compute_conviction_fading_detailed(ohlc_candles, normalize_by_range=True)
        last = results[-1]
        assert last.bull_avg == pytest.approx(0.0)
        assert last.bear_avg == pytest.approx(0.0)

    def test_custom_sma_period(self):
        """sma_period=5 changes required minimum bars."""
        candles = self._make_oc_candles(12, bull_body=3.0, bear_body=3.0)
        results = compute_conviction_fading_detailed(candles, sma_period=5, lookback=3)

        # min_bars = 5 - 1 + 3 = 7. Bar index 7 should have ratio data.
        assert results[7].bull_ratio is not None
        # Bar index 6 should not
        assert results[6].bull_ratio is None

    def test_custom_lookback(self):
        """lookback=3 uses different comparison point."""
        candles = self._make_oc_candles(
            20, bear_body=5.0, bear_decay_start=12, bear_decay_factor=0.2
        )
        results_lb3 = compute_conviction_fading_detailed(candles, lookback=3)
        results_lb5 = compute_conviction_fading_detailed(candles, lookback=5)

        # Different lookback can produce different fading results
        last_lb3 = results_lb3[-1]
        last_lb5 = results_lb5[-1]
        # Both should have ratio data
        assert last_lb3.bear_ratio is not None
        assert last_lb5.bear_ratio is not None

    def test_custom_threshold(self):
        """Tighter threshold = more fading detected."""
        candles = self._make_oc_candles(
            20, bear_body=5.0, bear_decay_start=10, bear_decay_factor=0.8
        )
        # threshold=0.9 (tight) — 20% decline triggers fading
        results_tight = compute_conviction_fading_detailed(candles, threshold=0.9)
        # threshold=0.5 (loose) — only 50%+ decline triggers fading
        results_loose = compute_conviction_fading_detailed(candles, threshold=0.5)

        last_tight = results_tight[-1]
        last_loose = results_loose[-1]
        # Tight threshold more likely to detect fading
        assert last_tight.bear_fading is True
        assert last_loose.bear_fading is False

    def test_prev_avg_zero(self):
        """When previous average is 0, fading=False, ratio=None."""
        base = ET.localize(datetime(2026, 2, 10, 6, 30, 0))
        # All candles are flat (open=close) → bull_body=0, bear_body=0
        candles = [(base + timedelta(minutes=i * 5), 6000.0, 6000.0) for i in range(20)]
        results = compute_conviction_fading_detailed(candles)

        last = results[-1]
        assert last.bull_fading is False
        assert last.bear_fading is False
        assert last.bull_ratio is None
        assert last.bear_ratio is None


# =============================================================================
# compute_atr
# =============================================================================


class TestComputeAtr:
    """Tests for compute_atr() — ATR with Wilder's smoothing."""

    def test_empty_candles(self):
        assert compute_atr([], 14) == []

    def test_single_candle(self):
        candle = [(datetime(2026, 1, 1, tzinfo=ET), 100.0, 105.0, 95.0, 102.0)]
        result = compute_atr(candle, 14)
        assert result == [None]

    def test_insufficient_candles_for_period(self):
        """With period=14, need at least 15 candles (14 TRs + 1 for prev close)."""
        base = datetime(2026, 1, 1, tzinfo=ET)
        candles = [(base + timedelta(minutes=i * 5), 100.0, 105.0, 95.0, 100.0) for i in range(10)]
        result = compute_atr(candles, 14)
        assert all(v is None for v in result)

    def test_constant_range_candles(self):
        """With identical ranges, ATR should equal the constant TR."""
        base = datetime(2026, 1, 1, tzinfo=ET)
        # 20 candles, each with H-L = 10, close = open (no gaps)
        candles = [(base + timedelta(minutes=i * 5), 100.0, 105.0, 95.0, 100.0) for i in range(20)]
        result = compute_atr(candles, 5)
        # TR = max(10, |105-100|, |95-100|) = 10 for all bars
        # SMA of first 5 TRs = 10. All subsequent ATRs = (10*4 + 10)/5 = 10
        # ATR values start at index 5 (period=5, offset by 1 for TR starting at bar 1)
        assert result[5] == pytest.approx(10.0)
        assert result[10] == pytest.approx(10.0)
        assert result[19] == pytest.approx(10.0)
        # First 5 values should be None
        assert all(v is None for v in result[:5])

    def test_increasing_range(self):
        """ATR should increase when ranges increase (Wilder's smoothing lags)."""
        base = datetime(2026, 1, 1, tzinfo=ET)
        # 10 candles with TR=10, then 10 candles with TR=20
        candles = []
        for i in range(20):
            h = 105.0 if i < 10 else 110.0
            l = 95.0 if i < 10 else 90.0
            candles.append((base + timedelta(minutes=i * 5), 100.0, h, l, 100.0))
        result = compute_atr(candles, 5)
        # At bar 5, ATR = 10 (all TRs are 10)
        assert result[5] == pytest.approx(10.0)
        # After switch to TR=20, ATR should rise but lag due to smoothing
        assert result[15] is not None
        assert result[15] > 10.0
        assert result[19] is not None
        assert result[19] > result[15]  # Still rising toward 20

    def test_result_length_matches_input(self):
        base = datetime(2026, 1, 1, tzinfo=ET)
        candles = [(base + timedelta(minutes=i * 5), 100.0, 105.0, 95.0, 100.0) for i in range(30)]
        result = compute_atr(candles, 14)
        assert len(result) == 30


class TestEvaluateWick:
    """Tests for evaluate_wick — pure wick-threshold logic."""

    def test_lower_wick_fires_bullish(self):
        # Bullish candle, long lower wick: O 100, H 110, L 0, C 108
        a = evaluate_wick(100.0, 110.0, 0.0, 108.0, threshold=100.0)
        assert a is not None
        assert a.side == "lower"
        assert a.bias == "bullish"
        assert a.wick_points == 100.0  # min(O,C)=100 - L=0

    def test_upper_wick_fires_bearish(self):
        # Bearish candle, long upper wick: O 50, H 200, L 40, C 45
        a = evaluate_wick(50.0, 200.0, 40.0, 45.0, threshold=100.0)
        assert a is not None
        assert a.side == "upper"
        assert a.bias == "bearish"
        assert a.wick_points == 150.0  # H=200 - max(O,C)=50

    def test_both_below_threshold_returns_none(self):
        assert evaluate_wick(100.0, 130.0, 70.0, 105.0, threshold=100.0) is None

    def test_both_above_returns_dominant(self):
        # lower wick 120, upper wick 110 → report the larger (lower)
        a = evaluate_wick(200.0, 310.0, 80.0, 200.0, threshold=100.0)
        assert a is not None
        assert a.side == "lower"
        assert a.wick_points == 120.0

    def test_exact_threshold_fires(self):
        a = evaluate_wick(100.0, 100.0, 0.0, 100.0, threshold=100.0)
        assert a is not None
        assert a.wick_points == 100.0

    def test_real_0600_candle_example(self):
        # MNQ 2026-06-02 06:00 PT 1H candle: O 30533, H 30603, L 30426.25, C 30596.75
        a = evaluate_wick(30533.0, 30603.0, 30426.25, 30596.75, threshold=100.0)
        assert a is not None
        assert a.side == "lower"
        assert a.bias == "bullish"
        assert a.wick_points == 106.75
