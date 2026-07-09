"""
Tolerance derivation for the additive backfill's "is this bar already covered?" probe.

A CSV row is skipped when a live row sits within half the CSV's own bar spacing.
That is what stops a thinned export (10m, or once-a-day) from burying the denser
5m live rows it was meant to sit beside.
"""

from datetime import datetime, timedelta

from routers.alerts_backfill import (
    _COVERAGE_TOLERANCE_CEILING,
    _COVERAGE_TOLERANCE_FLOOR,
    _coverage_tolerance,
    _median_spacing,
)


def _series(spacing_s: int, count: int) -> list[datetime]:
    base = datetime(2026, 7, 9, 6, 30)
    return [base + timedelta(seconds=spacing_s * i) for i in range(count)]


class TestMedianSpacing:
    def test_uniform_spacing(self):
        assert _median_spacing(_series(600, 10)) == timedelta(minutes=10)

    def test_unordered_input_is_sorted_first(self):
        ts = _series(300, 5)
        assert _median_spacing(list(reversed(ts))) == timedelta(minutes=5)

    def test_ignores_a_single_weekend_outlier(self):
        """A 2-day weekend hole must not drag the median off the real bar spacing."""
        ts = _series(600, 20)
        ts.append(ts[-1] + timedelta(days=2))
        assert _median_spacing(ts) == timedelta(minutes=10)

    def test_single_row_is_degenerate(self):
        assert _median_spacing([datetime(2026, 7, 9)]) == _COVERAGE_TOLERANCE_FLOOR * 2

    def test_empty_is_degenerate(self):
        assert _median_spacing([]) == _COVERAGE_TOLERANCE_FLOOR * 2


class TestCoverageTolerance:
    def test_ten_minute_csv_yields_to_five_minute_live(self):
        """Half of 10m is 5m — exactly far enough to find the neighbouring live bar."""
        assert _coverage_tolerance(_series(600, 10)) == timedelta(minutes=5)

    def test_daily_csv_is_clamped_to_the_ceiling(self):
        """Half a day would let one row claim to cover an entire session."""
        assert _coverage_tolerance(_series(86400, 10)) == _COVERAGE_TOLERANCE_CEILING

    def test_fast_csv_is_clamped_to_the_floor(self):
        """Below the floor, clock jitter (live at :02s, CSV at :00s) would miss."""
        assert _coverage_tolerance(_series(30, 10)) == _COVERAGE_TOLERANCE_FLOOR

    def test_single_row_csv_falls_back_to_the_floor(self):
        assert _coverage_tolerance([datetime(2026, 7, 9)]) == _COVERAGE_TOLERANCE_FLOOR

    def test_five_minute_csv_covers_its_own_cadence(self):
        """A same-cadence re-export still recognises the live rows it duplicates."""
        assert _coverage_tolerance(_series(300, 10)) == timedelta(seconds=150)
