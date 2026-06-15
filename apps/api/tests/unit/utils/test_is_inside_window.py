"""Tests for utils.time.is_inside_window — PT-bound TimeWindow check.

Covers the approval-required gate, but applicable to any TimeWindow-shaped
config consumer (the function is duck-typed for that reason).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import pytz

from constants.market import PT_TZ
from utils.time import is_inside_window


@dataclass
class _Window:
    """Minimal TimeWindow-shape for testing without pulling in Pydantic."""

    enabled: bool = True
    start: str = "06:30"
    end: str = "07:30"
    label: Optional[str] = None


def _pt(hh: int, mm: int = 0) -> datetime:
    """A weekday in 2026 (no DST transition), localized to PT at HH:MM."""
    return PT_TZ.localize(datetime(2026, 1, 6, hh, mm))


class TestIsInsideWindow:
    def test_none_window_returns_false(self) -> None:
        assert is_inside_window(None, at=_pt(7, 0)) is False

    def test_disabled_window_returns_false_even_when_time_inside(self) -> None:
        w = _Window(enabled=False, start="06:30", end="07:30")
        assert is_inside_window(w, at=_pt(7, 0)) is False

    def test_time_before_window_returns_false(self) -> None:
        w = _Window(start="06:30", end="07:30")
        assert is_inside_window(w, at=_pt(6, 29)) is False

    def test_time_inside_window_returns_true(self) -> None:
        w = _Window(start="06:30", end="07:30")
        assert is_inside_window(w, at=_pt(7, 0)) is True

    def test_time_after_window_returns_false(self) -> None:
        w = _Window(start="06:30", end="07:30")
        assert is_inside_window(w, at=_pt(7, 31)) is False

    def test_start_boundary_inclusive(self) -> None:
        w = _Window(start="06:30", end="07:30")
        assert is_inside_window(w, at=_pt(6, 30)) is True

    def test_end_boundary_inclusive(self) -> None:
        w = _Window(start="06:30", end="07:30")
        assert is_inside_window(w, at=_pt(7, 30)) is True

    def test_missing_start_returns_false(self) -> None:
        # Defensive: if a window has enabled=True but no times, treat as off.
        w = _Window(enabled=True, start="", end="07:30")
        assert is_inside_window(w, at=_pt(7, 0)) is False

    def test_utc_input_converted_to_pt_before_check(self) -> None:
        # 07:00 PT = 15:00 UTC during PST. Pass a UTC datetime — the function
        # must convert to PT before string-comparing against HH:MM.
        utc = pytz.utc.localize(datetime(2026, 1, 6, 15, 0))
        w = _Window(start="06:30", end="07:30")
        assert is_inside_window(w, at=utc) is True

    def test_uses_now_pt_when_at_not_provided(self) -> None:
        # A wide-open window (00:00–23:59 PT) is true for every minute of the
        # day, so this is a safe smoke test that the default `at=None` path
        # actually evaluates time-of-day instead of crashing or returning False.
        w_on = _Window(start="00:00", end="23:59", enabled=True)
        assert is_inside_window(w_on) is True

    def test_wrapping_window_after_start_before_midnight(self) -> None:
        # 15:00 -> 13:00 wraps midnight. 16:10 is in the evening leg.
        w = _Window(start="15:00", end="13:00")
        assert is_inside_window(w, at=_pt(16, 10)) is True

    def test_wrapping_window_after_midnight_before_end(self) -> None:
        w = _Window(start="15:00", end="13:00")
        assert is_inside_window(w, at=_pt(1, 0)) is True

    def test_wrapping_window_in_the_gap_returns_false(self) -> None:
        # 14:00 sits in the closed gap between end (13:00) and start (15:00).
        w = _Window(start="15:00", end="13:00")
        assert is_inside_window(w, at=_pt(14, 0)) is False

    def test_wrapping_window_start_boundary_inclusive(self) -> None:
        w = _Window(start="15:00", end="13:00")
        assert is_inside_window(w, at=_pt(15, 0)) is True

    def test_wrapping_window_end_boundary_inclusive(self) -> None:
        w = _Window(start="15:00", end="13:00")
        assert is_inside_window(w, at=_pt(13, 0)) is True

    def test_malformed_start_returns_false(self) -> None:
        w = _Window(start="25:00", end="13:00")
        assert is_inside_window(w, at=_pt(16, 10)) is False
