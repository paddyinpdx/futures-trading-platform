"""
Tests for the night-time push downgrade in pushover_service.

Inside the configured PT quiet window, priority-1 pushes are downgraded to
priority-0 so they respect Pushover's per-app Quiet Hours instead of buzzing
the operator's watch. Emergency (P2) and quiet (P0/P−1) priorities pass
through untouched. The window may wrap midnight.
"""

import pytest

from services import pushover_service


@pytest.fixture(autouse=True)
def reset_quiet_state():
    """Restore module-global quiet state after each test."""
    yield
    pushover_service.configure_quiet_downgrade(enabled=False, start="", end="")


def _configure(start: str, end: str, *, enabled: bool = True) -> None:
    pushover_service.configure_quiet_downgrade(enabled=enabled, start=start, end=end)


class TestInQuietWindow:
    def test_overnight_window_inside_after_start(self):
        _configure("22:00", "05:30")
        assert pushover_service._in_quiet_window("23:15") is True

    def test_overnight_window_inside_before_end(self):
        _configure("22:00", "05:30")
        assert pushover_service._in_quiet_window("04:00") is True

    def test_overnight_window_inclusive_bounds(self):
        _configure("22:00", "05:30")
        assert pushover_service._in_quiet_window("22:00") is True
        assert pushover_service._in_quiet_window("05:30") is True

    def test_overnight_window_outside(self):
        _configure("22:00", "05:30")
        assert pushover_service._in_quiet_window("05:31") is False
        assert pushover_service._in_quiet_window("12:00") is False
        assert pushover_service._in_quiet_window("21:59") is False

    def test_same_day_window(self):
        _configure("09:00", "17:00")
        assert pushover_service._in_quiet_window("12:00") is True
        assert pushover_service._in_quiet_window("08:59") is False
        assert pushover_service._in_quiet_window("17:01") is False

    def test_disabled_returns_false(self):
        _configure("22:00", "05:30", enabled=False)
        assert pushover_service._in_quiet_window("23:00") is False

    def test_unset_bounds_return_false(self):
        _configure("", "", enabled=True)
        assert pushover_service._in_quiet_window("23:00") is False


class TestEffectivePriority:
    def test_p1_downgraded_inside_window(self):
        _configure("22:00", "05:30")
        assert pushover_service._effective_priority(1, "23:00") == 0

    def test_p1_untouched_outside_window(self):
        _configure("22:00", "05:30")
        assert pushover_service._effective_priority(1, "12:00") == 1

    def test_p2_never_downgraded(self):
        _configure("22:00", "05:30")
        assert pushover_service._effective_priority(2, "23:00") == 2

    def test_p0_passes_through(self):
        _configure("22:00", "05:30")
        assert pushover_service._effective_priority(0, "23:00") == 0

    def test_low_priority_passes_through(self):
        _configure("22:00", "05:30")
        assert pushover_service._effective_priority(-1, "23:00") == -1

    def test_p1_untouched_when_disabled(self):
        _configure("22:00", "05:30", enabled=False)
        assert pushover_service._effective_priority(1, "23:00") == 1


class TestSendPriorityBypass:
    """bypass_quiet exempts a push from the overnight downgrade (e.g. deep-profit
    milestone) while every other P1 still downgrades inside the window."""

    def test_bypass_keeps_raw_p1_inside_window(self):
        _configure("22:00", "05:30")
        assert pushover_service._send_priority(1, bypass_quiet=True, at_hhmm="03:00") == 1

    def test_no_bypass_downgrades_p1_inside_window(self):
        _configure("22:00", "05:30")
        assert pushover_service._send_priority(1, bypass_quiet=False, at_hhmm="03:00") == 0

    def test_bypass_noop_outside_window(self):
        _configure("22:00", "05:30")
        assert pushover_service._send_priority(1, bypass_quiet=True, at_hhmm="12:00") == 1
        assert pushover_service._send_priority(1, bypass_quiet=False, at_hhmm="12:00") == 1
