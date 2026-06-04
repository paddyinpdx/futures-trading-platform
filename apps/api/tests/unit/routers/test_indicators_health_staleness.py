"""
Tests for indicator-heartbeat staleness logic.

`_most_recent_expected_fire_pt` anchors staleness to the indicator's known
daily fire schedule (e.g. 06:35 PT for 5m RTH charts). This eliminates the
daily flicker where a "24h since last beat" indicator would briefly look
stale in the morning between yesterday's beat and today's expected beat.
"""

from datetime import datetime

import pytest
import pytz

from routers.alerts import _most_recent_expected_fire_pt


PT = pytz.timezone("America/Los_Angeles")


def _pt(year: int, month: int, day: int, hour: int, minute: int) -> datetime:
    return PT.localize(datetime(year, month, day, hour, minute))


class TestMostRecentExpectedFire:
    """Anchored-to-schedule staleness boundary."""

    def test_before_todays_expected_fire_returns_yesterday(self):
        """Tuesday 06:30 PT, fire time 06:35 → most-recent expected is Monday 06:35."""
        now = _pt(2026, 3, 3, 6, 30)  # Tuesday
        assert _most_recent_expected_fire_pt(now, "06:35") == _pt(2026, 3, 2, 6, 35)

    def test_after_todays_expected_fire_returns_today(self):
        """Tuesday 07:00 PT, fire time 06:35 → most-recent expected is Tuesday 06:35."""
        now = _pt(2026, 3, 3, 7, 0)  # Tuesday
        assert _most_recent_expected_fire_pt(now, "06:35") == _pt(2026, 3, 3, 6, 35)

    def test_at_exact_fire_time_still_within_grace(self):
        """At 06:35:00 exactly, before grace expires (10min default), today's
        beat is not yet overdue — most-recent expected is yesterday's."""
        now = _pt(2026, 3, 3, 6, 35)
        assert _most_recent_expected_fire_pt(now, "06:35") == _pt(2026, 3, 2, 6, 35)

    def test_grace_window_boundary(self):
        """At fire_time + 10min exactly (grace boundary), today's fire is
        overdue. At fire_time + 9min, still yesterday's."""
        # 06:44 → grace not yet expired (9m < 10m default)
        assert _most_recent_expected_fire_pt(_pt(2026, 3, 3, 6, 44), "06:35") == _pt(
            2026, 3, 2, 6, 35
        )
        # 06:45 → grace expired
        assert _most_recent_expected_fire_pt(_pt(2026, 3, 3, 6, 45), "06:35") == _pt(
            2026, 3, 3, 6, 35
        )

    def test_monday_morning_uses_friday_not_sunday_or_saturday(self):
        """Monday 06:30 PT (before today's fire) — yesterday is Sunday (no fire)
        and the day before is Saturday (no fire). Most-recent expected = Friday."""
        # Monday 2026-03-09 06:30 PT
        now = _pt(2026, 3, 9, 6, 30)
        # Yesterday = Sunday 2026-03-08, Saturday 2026-03-07, Friday 2026-03-06
        assert _most_recent_expected_fire_pt(now, "06:35") == _pt(2026, 3, 6, 6, 35)

    def test_saturday_uses_friday(self):
        """Saturday at any time → most-recent expected is Friday."""
        # Saturday 2026-03-07 10:00 PT
        now = _pt(2026, 3, 7, 10, 0)
        # Even though "today" 06:35 is past, today is Saturday (no fire);
        # skip back to Friday.
        assert _most_recent_expected_fire_pt(now, "06:35") == _pt(2026, 3, 6, 6, 35)

    def test_sunday_uses_friday(self):
        """Sunday at any time → most-recent expected is Friday."""
        now = _pt(2026, 3, 8, 10, 0)
        assert _most_recent_expected_fire_pt(now, "06:35") == _pt(2026, 3, 6, 6, 35)

    def test_one_hour_chart_fire_time(self):
        """1H chart indicators fire at 07:00 PT. Boundary works the same."""
        # Tuesday 06:59 (before today's 07:00 fire)
        assert _most_recent_expected_fire_pt(_pt(2026, 3, 3, 6, 59), "07:00") == _pt(
            2026, 3, 2, 7, 0
        )
        # Tuesday 07:11 (after fire + grace)
        assert _most_recent_expected_fire_pt(_pt(2026, 3, 3, 7, 11), "07:00") == _pt(
            2026, 3, 3, 7, 0
        )

    def test_one_minute_chart_fire_time(self):
        """1m chart indicators fire at 06:31 PT (06:30 RTH-open bar confirms)."""
        # Tuesday 06:29 (before today's 06:31)
        assert _most_recent_expected_fire_pt(_pt(2026, 3, 3, 6, 29), "06:31") == _pt(
            2026, 3, 2, 6, 31
        )
        # Tuesday 06:42 (after fire + grace)
        assert _most_recent_expected_fire_pt(_pt(2026, 3, 3, 6, 42), "06:31") == _pt(
            2026, 3, 3, 6, 31
        )


class TestNoFlickerWindow:
    """Regression for the 'every day red→green flicker' the operator reported.

    With the old age-based threshold (>= 26h), an indicator could briefly
    flash stale if its yesterday-beat-time was 26+ hours ago even though
    today's beat was still on schedule. The anchored logic uses the next
    expected fire (+ grace) as the boundary instead.
    """

    @pytest.mark.parametrize(
        "fire_time,now_hh,now_mm",
        [
            # 5m RTH (06:35) — pre-today and post-today both should be OK if
            # last_seen was yesterday's expected fire.
            ("06:35", 5, 30),
            ("06:35", 6, 30),
            ("06:35", 6, 35),  # at fire time, within grace
            ("06:35", 6, 44),  # within grace
            # 1H (07:00)
            ("07:00", 6, 59),
            ("07:00", 7, 9),  # within grace
            # 1m (06:31)
            ("06:31", 6, 30),
            ("06:31", 6, 40),  # within grace
        ],
    )
    def test_yesterdays_fire_is_not_stale_if_we_havent_reached_todays_grace(
        self, fire_time, now_hh, now_mm
    ):
        now = _pt(2026, 3, 3, now_hh, now_mm)
        most_recent = _most_recent_expected_fire_pt(now, fire_time)
        # Yesterday's expected fire is at the boundary; last_seen at that
        # time would NOT be stale (last_seen >= most_recent).
        hh, mm = fire_time.split(":")
        yesterday_fire = _pt(2026, 3, 2, int(hh), int(mm))
        assert yesterday_fire >= most_recent, (
            f"Yesterday's fire {yesterday_fire} should be >= most-recent expected "
            f"{most_recent} at now={now}; current logic would flicker"
        )
