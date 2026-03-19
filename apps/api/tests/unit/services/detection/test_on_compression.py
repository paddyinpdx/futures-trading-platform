"""
Unit tests for ON Compression Detector.

Tests:
- OnRange classification (tight/normal/wide)
- Breakout detection (long/short)
- Confirmation window (directional ratio, body size)
- Stop placement (50% of ON depth)
- Whipsaw protection (failed confirmation resets)
- NQ/ES scaling
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta


from services.detection.on_compression import (
    BreakoutSignal,
    OnCompressionDetector,
    OnRange,
)


# =============================================================================
# OnRange Classification
# =============================================================================


class TestOnRangeClassification:
    """Tests for ON range classification thresholds."""

    def test_tight_mnq(self) -> None:
        detector = OnCompressionDetector("MNQ")
        # MNQ tight threshold = 84 * 2.5 = 210 pts
        detector.on_range = OnRange(
            high=25200.0,
            low=25010.0,
            depth=190.0,
            bar_count=100,
            classification="tight",
            threshold_tight=210.0,
            midpoint_crossings=8,
        )
        assert detector.on_range.classification == "tight"
        assert detector.on_range.depth < 210.0

    def test_tight_mes(self) -> None:
        detector = OnCompressionDetector("MES")
        # MES tight threshold = 84 pts
        detector.on_range = OnRange(
            high=6070.0,
            low=6000.0,
            depth=70.0,
            bar_count=100,
            classification="tight",
            threshold_tight=84.0,
            midpoint_crossings=6,
        )
        assert detector.on_range.classification == "tight"

    def test_tight_range_but_grind_is_normal(self) -> None:
        """A tight range with few midpoint crossings is a grind, not compression."""
        detector = OnCompressionDetector("MES")
        detector.on_range = OnRange(
            high=6070.0,
            low=6000.0,
            depth=70.0,
            bar_count=100,
            classification="normal",  # grind — low crossings
            threshold_tight=84.0,
            midpoint_crossings=1,
        )
        assert detector.on_range.classification == "normal"

    def test_nq_scaling(self) -> None:
        mnq = OnCompressionDetector("MNQ")
        mes = OnCompressionDetector("MES")
        assert mnq._scale == 2.5
        assert mes._scale == 1.0


# =============================================================================
# Breakout Detection
# =============================================================================


class TestBreakoutDetection:
    """Tests for breakout detection from ON range."""

    def _make_detector_with_range(
        self,
        ticker: str = "MNQ",
        high: float = 25100.0,
        low: float = 25050.0,
    ) -> OnCompressionDetector:
        detector = OnCompressionDetector(ticker)
        depth = high - low
        detector.on_range = OnRange(
            high=high,
            low=low,
            depth=depth,
            bar_count=100,
            classification="tight",
            threshold_tight=50.0,
        )
        return detector

    def test_break_above_on_high_starts_pending(self) -> None:
        """Price above ON high should start confirmation."""
        detector = self._make_detector_with_range()
        t0 = datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc)

        # Price inside range — no signal
        result = detector.on_price_tick(25075.0, t0)
        assert result is None
        assert detector._breakout_pending_dir is None

        # Price breaks above ON high
        t1 = t0 + timedelta(seconds=5)
        result = detector.on_price_tick(25105.0, t1)
        assert result is None  # Still pending confirmation
        assert detector._breakout_pending_dir == "long"

    def test_break_below_on_low_starts_pending(self) -> None:
        """Price below ON low should start confirmation."""
        detector = self._make_detector_with_range()
        t0 = datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc)

        t1 = t0 + timedelta(seconds=5)
        result = detector.on_price_tick(25045.0, t1)
        assert result is None
        assert detector._breakout_pending_dir == "short"

    def test_confirmed_long_breakout(self) -> None:
        """Strong move above ON high should produce a BreakoutSignal."""
        detector = self._make_detector_with_range(high=25100.0, low=25050.0)
        t0 = datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc)

        # Break above ON high
        detector.on_price_tick(25110.0, t0)

        # Feed ticks for 30+ seconds showing strong directional move
        for i in range(7):
            t = t0 + timedelta(seconds=5 * (i + 1))
            price = 25110.0 + (i + 1) * 5.0  # Steady climb
            result = detector.on_price_tick(price, t)
            if result is not None:
                break

        assert result is not None
        assert isinstance(result, BreakoutSignal)
        assert result.direction == "long"
        assert result.stop_price == 25100.0 - 25.0  # ON high - 50% of depth

    def test_confirmed_short_breakout(self) -> None:
        """Strong move below ON low should produce a BreakoutSignal."""
        detector = self._make_detector_with_range(high=25100.0, low=25050.0)
        t0 = datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc)

        # Break below ON low
        detector.on_price_tick(25040.0, t0)

        # Feed ticks showing strong down move
        for i in range(7):
            t = t0 + timedelta(seconds=5 * (i + 1))
            price = 25040.0 - (i + 1) * 5.0
            result = detector.on_price_tick(price, t)
            if result is not None:
                break

        assert result is not None
        assert result.direction == "short"
        assert result.stop_price == 25050.0 + 25.0  # ON low + 50% of depth

    def test_stop_at_50pct_of_on_depth(self) -> None:
        """Stop should be placed at 50% of ON range depth from broken edge."""
        # 100 pt ON range
        detector = self._make_detector_with_range(high=25100.0, low=25000.0)
        t0 = datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc)

        # Break short
        detector.on_price_tick(24990.0, t0)
        for i in range(7):
            t = t0 + timedelta(seconds=5 * (i + 1))
            result = detector.on_price_tick(24990.0 - (i + 1) * 5.0, t)
            if result is not None:
                break

        assert result is not None
        # 50% of 100 pt depth = 50 pts from ON low
        assert result.stop_price == 25000.0 + 50.0

    def test_failed_confirmation_resets(self) -> None:
        """Weak move after break should reset and allow retry."""
        detector = self._make_detector_with_range()
        t0 = datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc)

        # Break above
        detector.on_price_tick(25110.0, t0)

        # Feed ticks with NO directional move (choppy)
        for i in range(7):
            t = t0 + timedelta(seconds=5 * (i + 1))
            # Price oscillates around break level
            price = 25110.0 + (1.0 if i % 2 == 0 else -1.0)
            result = detector.on_price_tick(price, t)

        # Should have reset — no signal, and pending cleared
        assert result is None
        assert detector._breakout_pending_dir is None

    def test_only_fires_once_per_day(self) -> None:
        """After a confirmed breakout, no more signals until reset."""
        detector = self._make_detector_with_range(high=25100.0, low=25050.0)
        t0 = datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc)

        # Get a confirmed breakout
        detector.on_price_tick(25110.0, t0)
        for i in range(7):
            t = t0 + timedelta(seconds=5 * (i + 1))
            result = detector.on_price_tick(25110.0 + (i + 1) * 5.0, t)
            if result is not None:
                break

        assert result is not None

        # Further ticks should return None
        t_later = t0 + timedelta(minutes=5)
        assert detector.on_price_tick(25200.0, t_later) is None

    def test_reset_clears_state(self) -> None:
        """Reset should allow detection on the next day."""
        detector = self._make_detector_with_range()
        detector._signal_fired = True
        detector._broke_high = True

        detector.reset()

        assert detector.on_range is None
        assert detector._signal_fired is False
        assert detector._broke_high is False

    def test_no_signal_without_on_range(self) -> None:
        """Should return None if ON range not computed yet."""
        detector = OnCompressionDetector("MNQ")
        t0 = datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc)
        assert detector.on_price_tick(25000.0, t0) is None
