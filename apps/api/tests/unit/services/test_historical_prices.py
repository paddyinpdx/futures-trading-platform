"""
Unit tests for historical prices service.
"""

from datetime import date, datetime, time

import pytz

from constants.market import RTH_OPEN_TIME
from services.historical_prices import (
    PRICE_GRANULARITY_SECONDS,
    PT,
    PriceDataResult,
    _bucket_timestamp,
    _calculate_expected_timestamps,
    _identify_gaps,
)


class TestCalculateExpectedTimestamps:
    """Tests for expected timestamp calculation."""

    def test_calculates_correct_count(self):
        """Should calculate 4,680 timestamps for a 6.5 hour day at 5-second intervals."""
        target_date = date(2026, 1, 16)
        timestamps = _calculate_expected_timestamps(target_date)

        # 6.5 hours = 390 minutes = 23,400 seconds
        # 23,400 / 5 = 4,680 timestamps
        expected_count = (6 * 60 + 30) * 60 // PRICE_GRANULARITY_SECONDS
        assert len(timestamps) == expected_count
        assert len(timestamps) == 4680

    def test_starts_at_market_open(self):
        """First timestamp should be market open."""
        target_date = date(2026, 1, 16)
        timestamps = _calculate_expected_timestamps(target_date)

        first = timestamps[0]
        assert first.hour == RTH_OPEN_TIME.hour
        assert first.minute == RTH_OPEN_TIME.minute
        assert first.second == 0

    def test_ends_before_market_close(self):
        """Last timestamp should be just before market close."""
        target_date = date(2026, 1, 16)
        timestamps = _calculate_expected_timestamps(target_date)

        last = timestamps[-1]
        # Should be 5 seconds before 13:00
        assert last.hour == 12
        assert last.minute == 59
        assert last.second == 55

    def test_all_timestamps_have_timezone(self):
        """All timestamps should be timezone-aware (PT)."""
        target_date = date(2026, 1, 16)
        timestamps = _calculate_expected_timestamps(target_date)

        for ts in timestamps:
            assert ts.tzinfo is not None


class TestBucketTimestamp:
    """Tests for timestamp bucketing."""

    def test_exact_bucket_boundary(self):
        """Timestamp exactly on bucket boundary stays there."""
        ts = PT.localize(datetime(2026, 1, 16, 6, 30, 0))
        bucket = _bucket_timestamp(ts)

        assert bucket.hour == 6
        assert bucket.minute == 30
        assert bucket.second == 0

    def test_rounds_down_within_bucket(self):
        """Timestamp within a bucket rounds down to bucket start."""
        ts = PT.localize(datetime(2026, 1, 16, 6, 30, 3))
        bucket = _bucket_timestamp(ts)

        assert bucket.hour == 6
        assert bucket.minute == 30
        assert bucket.second == 0

    def test_rounds_down_at_bucket_end(self):
        """Timestamp at end of bucket (4.999s) rounds down."""
        ts = PT.localize(datetime(2026, 1, 16, 6, 30, 4))
        bucket = _bucket_timestamp(ts)

        assert bucket.hour == 6
        assert bucket.minute == 30
        assert bucket.second == 0

    def test_next_bucket_at_boundary(self):
        """Timestamp at next bucket boundary is in next bucket."""
        ts = PT.localize(datetime(2026, 1, 16, 6, 30, 5))
        bucket = _bucket_timestamp(ts)

        assert bucket.hour == 6
        assert bucket.minute == 30
        assert bucket.second == 5

    def test_handles_utc_input(self):
        """Should handle UTC timestamps correctly."""
        # 6:30 PT = 14:30 UTC (during PST)
        ts = pytz.UTC.localize(datetime(2026, 1, 16, 14, 30, 3))
        bucket = _bucket_timestamp(ts)

        # Should bucket to 6:30:00 PT
        assert bucket.tzinfo is not None
        assert str(bucket.tzinfo).startswith("America/Los_Angeles")
        assert bucket.hour == 6
        assert bucket.minute == 30
        assert bucket.second == 0


class TestIdentifyGaps:
    """Tests for gap identification."""

    def test_no_gaps_when_fully_covered(self):
        """Should return empty list when all timestamps covered."""
        expected = [
            PT.localize(datetime(2026, 1, 16, 6, 30, 0)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 5)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 10)),
        ]
        covered = set(expected)

        gaps = _identify_gaps(expected, covered)
        assert gaps == []

    def test_single_gap_at_start(self):
        """Should identify gap at start."""
        expected = [
            PT.localize(datetime(2026, 1, 16, 6, 30, 0)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 5)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 10)),
        ]
        covered = {expected[1], expected[2]}  # Missing first

        gaps = _identify_gaps(expected, covered)
        assert len(gaps) == 1
        assert gaps[0].start == expected[0]
        assert gaps[0].missing_points == 1

    def test_single_gap_in_middle(self):
        """Should identify gap in middle."""
        expected = [
            PT.localize(datetime(2026, 1, 16, 6, 30, 0)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 5)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 10)),
        ]
        covered = {expected[0], expected[2]}  # Missing middle

        gaps = _identify_gaps(expected, covered)
        assert len(gaps) == 1
        assert gaps[0].start == expected[1]
        assert gaps[0].missing_points == 1

    def test_contiguous_gap(self):
        """Should merge contiguous missing points into one gap."""
        expected = [
            PT.localize(datetime(2026, 1, 16, 6, 30, 0)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 5)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 10)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 15)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 20)),
        ]
        covered = {expected[0], expected[4]}  # Missing 3 in middle

        gaps = _identify_gaps(expected, covered)
        assert len(gaps) == 1
        assert gaps[0].start == expected[1]
        assert gaps[0].end == expected[3]
        assert gaps[0].missing_points == 3

    def test_multiple_gaps(self):
        """Should identify multiple separate gaps."""
        expected = [
            PT.localize(datetime(2026, 1, 16, 6, 30, 0)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 5)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 10)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 15)),
            PT.localize(datetime(2026, 1, 16, 6, 30, 20)),
        ]
        covered = {expected[0], expected[2], expected[4]}  # Missing 1, 3

        gaps = _identify_gaps(expected, covered)
        assert len(gaps) == 2
        assert gaps[0].missing_points == 1
        assert gaps[1].missing_points == 1


class TestPriceDataResult:
    """Tests for PriceDataResult dataclass."""

    def test_coverage_pct_complete(self):
        """100% coverage when actual equals expected."""
        result = PriceDataResult(
            ticker="SPX",
            date=date(2026, 1, 16),
            expected_count=100,
            actual_count=100,
        )
        assert result.coverage_pct == 100.0
        assert result.is_complete is True

    def test_coverage_pct_partial(self):
        """Partial coverage calculated correctly."""
        result = PriceDataResult(
            ticker="SPX",
            date=date(2026, 1, 16),
            expected_count=100,
            actual_count=75,
            gap_count=25,
        )
        assert result.coverage_pct == 75.0
        assert result.is_complete is False

    def test_coverage_pct_empty(self):
        """Zero coverage when no data."""
        result = PriceDataResult(
            ticker="SPX",
            date=date(2026, 1, 16),
            expected_count=100,
            actual_count=0,
            gap_count=100,
        )
        assert result.coverage_pct == 0.0
        assert result.is_complete is False

    def test_is_complete_with_zero_gaps(self):
        """is_complete is True only when gap_count is 0."""
        result = PriceDataResult(
            ticker="SPX",
            date=date(2026, 1, 16),
            expected_count=100,
            actual_count=100,
            gap_count=0,
        )
        assert result.is_complete is True


class TestCalendarAwareTimestamps:
    """Tests for calendar-aware _calculate_expected_timestamps with ticker."""

    def test_holiday_returns_empty_list(self):
        """Thanksgiving should return no expected timestamps."""
        # 2025-11-27 is Thanksgiving
        timestamps = _calculate_expected_timestamps(date(2025, 11, 27), ticker="MES")
        assert timestamps == []

    def test_christmas_returns_empty_list(self):
        """Christmas should return no expected timestamps."""
        timestamps = _calculate_expected_timestamps(date(2025, 12, 25), ticker="SPX")
        assert timestamps == []

    def test_weekend_returns_empty_list(self):
        """Saturday should return no expected timestamps."""
        # 2026-01-03 is a Saturday
        timestamps = _calculate_expected_timestamps(date(2026, 1, 3), ticker="MES")
        assert timestamps == []

    def test_regular_day_matches_hardcoded(self):
        """Regular trading day with ticker should match without ticker."""
        target_date = date(2026, 1, 16)  # Regular Friday
        without_ticker = _calculate_expected_timestamps(target_date)
        with_ticker = _calculate_expected_timestamps(target_date, ticker="MES")
        assert len(with_ticker) == len(without_ticker)
        assert with_ticker == without_ticker

    def test_early_close_has_fewer_timestamps(self):
        """Day after Thanksgiving should have fewer timestamps than a regular day."""
        regular_day = date(2026, 1, 16)  # Regular Friday
        early_close = date(2025, 11, 28)  # Day after Thanksgiving

        regular_count = len(_calculate_expected_timestamps(regular_day, ticker="MES"))
        early_count = len(_calculate_expected_timestamps(early_close, ticker="MES"))

        assert early_count < regular_count
        assert early_count > 0  # Still a trading day

    def test_early_close_ends_before_standard_close(self):
        """Early close day's last timestamp should be before 13:00 PT."""
        timestamps = _calculate_expected_timestamps(date(2025, 11, 28), ticker="MES")
        assert len(timestamps) > 0
        last_ts = timestamps[-1]
        assert last_ts.hour < 13 or (last_ts.hour == 12 and last_ts.minute < 59)

    def test_without_ticker_still_uses_hardcoded(self):
        """Without ticker, holidays still produce timestamps (backward compat)."""
        # Thanksgiving without ticker: still uses hardcoded hours
        timestamps = _calculate_expected_timestamps(date(2025, 11, 27))
        assert len(timestamps) == 4680  # Full standard day

    def test_start_time_still_works_with_ticker(self):
        """Custom start_time should work together with ticker."""
        target_date = date(2026, 1, 16)
        full_day = _calculate_expected_timestamps(target_date, ticker="MES")
        from_10am = _calculate_expected_timestamps(
            target_date, start_time=time(10, 0), ticker="MES"
        )
        assert len(from_10am) < len(full_day)
        assert from_10am[0].hour == 10
        assert from_10am[0].minute == 0
