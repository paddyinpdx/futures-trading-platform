"""Tests for session-boundary time functions in utils/time.py."""

from datetime import date, datetime

import pytz
import pytest

from constants.market import PT_TZ
from utils.time import session_range_utc, session_start_pt, to_pt, trading_date_for

UTC = pytz.utc


class TestSessionRangeUtc:
    """session_range_utc(trading_date) → (prev day 15:00 PT UTC, trading_date 15:00 PT UTC)."""

    def test_normal_weekday_pst(self) -> None:
        """Jan 6 (PST, UTC-8): expect Jan 5 23:00Z → Jan 6 23:00Z."""
        start, end = session_range_utc(date(2026, 1, 6))
        assert start == datetime(2026, 1, 5, 23, 0, tzinfo=UTC)
        assert end == datetime(2026, 1, 6, 23, 0, tzinfo=UTC)

    def test_normal_weekday_pdt(self) -> None:
        """Jun 3 (PDT, UTC-7): expect Jun 2 22:00Z → Jun 3 22:00Z."""
        start, end = session_range_utc(date(2026, 6, 3))
        assert start == datetime(2026, 6, 2, 22, 0, tzinfo=UTC)
        assert end == datetime(2026, 6, 3, 22, 0, tzinfo=UTC)

    def test_spring_forward_dst(self) -> None:
        """Mar 8 2026: clocks spring forward at 2 AM. Session spans the DST change.

        Mar 7 15:00 PST = Mar 7 23:00 UTC (PST = UTC-8)
        Mar 8 15:00 PDT = Mar 8 22:00 UTC (PDT = UTC-7)
        Session is 23 hours.
        """
        start, end = session_range_utc(date(2026, 3, 8))
        assert start == datetime(2026, 3, 7, 23, 0, tzinfo=UTC)
        assert end == datetime(2026, 3, 8, 22, 0, tzinfo=UTC)
        assert (end - start).total_seconds() == 23 * 3600

    def test_fall_back_dst(self) -> None:
        """Nov 1 2026: clocks fall back at 2 AM. Session spans the DST change.

        Oct 31 15:00 PDT = Oct 31 22:00 UTC (PDT = UTC-7)
        Nov 1 15:00 PST = Nov 1 23:00 UTC (PST = UTC-8)
        Session is 25 hours.
        """
        start, end = session_range_utc(date(2026, 11, 1))
        assert start == datetime(2026, 10, 31, 22, 0, tzinfo=UTC)
        assert end == datetime(2026, 11, 1, 23, 0, tzinfo=UTC)
        assert (end - start).total_seconds() == 25 * 3600

    def test_monday_includes_sunday_open(self) -> None:
        """Monday Jan 5 session = Sunday Jan 4 15:00 PT → Monday Jan 5 15:00 PT."""
        start, end = session_range_utc(date(2026, 1, 5))
        # Sunday 15:00 PST = Sunday 23:00 UTC
        assert start == datetime(2026, 1, 4, 23, 0, tzinfo=UTC)
        assert end == datetime(2026, 1, 5, 23, 0, tzinfo=UTC)


class TestSessionStartPt:
    """session_start_pt(trading_date) → prev day 15:00 PT, tz-aware."""

    def test_returns_prev_day_3pm(self) -> None:
        result = session_start_pt(date(2026, 1, 6))
        assert result.hour == 15
        assert result.day == 5
        assert result.tzinfo is not None

    def test_dst_aware(self) -> None:
        """During PDT, offset should be UTC-7."""
        result = session_start_pt(date(2026, 6, 3))
        utc_offset = result.utcoffset()
        assert utc_offset is not None
        assert utc_offset.total_seconds() == -7 * 3600


class TestTradingDateFor:
    """trading_date_for(dt) maps a timestamp to the trading date it belongs to."""

    def test_morning_rth_returns_today(self) -> None:
        """10 AM PT on Jan 6 → trading date Jan 6."""
        dt = PT_TZ.localize(datetime(2026, 1, 6, 10, 0))
        assert trading_date_for(dt) == date(2026, 1, 6)

    def test_midnight_returns_today(self) -> None:
        """Midnight PT on Jan 6 → trading date Jan 6 (ON session)."""
        dt = PT_TZ.localize(datetime(2026, 1, 6, 0, 0))
        assert trading_date_for(dt) == date(2026, 1, 6)

    def test_after_session_boundary_returns_tomorrow(self) -> None:
        """4 PM PT on Jan 5 → trading date Jan 6 (ON session started)."""
        dt = PT_TZ.localize(datetime(2026, 1, 5, 16, 0))
        assert trading_date_for(dt) == date(2026, 1, 6)

    def test_exactly_3pm_returns_tomorrow(self) -> None:
        """Exactly 15:00 PT on Jan 5 → trading date Jan 6."""
        dt = PT_TZ.localize(datetime(2026, 1, 5, 15, 0))
        assert trading_date_for(dt) == date(2026, 1, 6)

    def test_just_before_3pm_returns_today(self) -> None:
        """14:59 PT on Jan 5 → trading date Jan 5."""
        dt = PT_TZ.localize(datetime(2026, 1, 5, 14, 59))
        assert trading_date_for(dt) == date(2026, 1, 5)

    def test_utc_input_converted(self) -> None:
        """UTC datetime is properly converted to PT before comparison."""
        # Jan 6 00:00 UTC = Jan 5 16:00 PST → trading date Jan 6
        dt = datetime(2026, 1, 6, 0, 0, tzinfo=UTC)
        assert trading_date_for(dt) == date(2026, 1, 6)

    def test_friday_evening_returns_saturday(self) -> None:
        """Friday 4 PM → Saturday (technically correct; callers must handle weekends)."""
        dt = PT_TZ.localize(datetime(2026, 1, 2, 16, 0))  # Friday
        assert trading_date_for(dt) == date(2026, 1, 3)  # Saturday

    @pytest.mark.parametrize(
        "hour,expected_date",
        [
            (14, date(2026, 3, 8)),  # Before DST change, before 3PM → same day
            (16, date(2026, 3, 9)),  # After DST change, after 3PM → next day
        ],
    )
    def test_dst_transition_day(self, hour: int, expected_date: date) -> None:
        """Spring-forward day (Mar 8 2026) — hour comparison uses PT."""
        dt = PT_TZ.localize(datetime(2026, 3, 8, hour, 0))
        assert trading_date_for(dt) == expected_date


class TestToPt:
    """to_pt(dt) converts any tz-aware datetime to PT."""

    def test_utc_to_pt_pst(self) -> None:
        """UTC 23:00 Jan 5 = PST 15:00 Jan 5 (UTC-8)."""
        dt = datetime(2026, 1, 5, 23, 0, tzinfo=UTC)
        result = to_pt(dt)
        assert result.hour == 15
        assert result.day == 5
        assert result.tzname() == "PST"

    def test_utc_to_pt_pdt(self) -> None:
        """UTC 22:00 Jun 3 = PDT 15:00 Jun 3 (UTC-7)."""
        dt = datetime(2026, 6, 3, 22, 0, tzinfo=UTC)
        result = to_pt(dt)
        assert result.hour == 15
        assert result.day == 3
        assert result.tzname() == "PDT"

    def test_pt_to_pt_noop(self) -> None:
        """Already-PT datetime should be unchanged."""
        dt = PT_TZ.localize(datetime(2026, 1, 6, 10, 0))
        result = to_pt(dt)
        assert result == dt

    def test_weekday_preserved(self) -> None:
        """Friday 21:55 UTC = Friday 13:55 PST — weekday must be correct."""
        dt = datetime(2026, 3, 6, 21, 55, tzinfo=UTC)  # Friday
        result = to_pt(dt)
        assert result.weekday() == 4  # Friday
        assert result.hour == 13
        assert result.minute == 55
