"""ON session helpers — shared by MAC and other ON-session logic."""

from __future__ import annotations

from datetime import datetime

# ON session: 15:00 - 06:30 PT
_ON_START_MINUTES = 15 * 60  # 900
_ON_END_MINUTES = 6 * 60 + 30  # 390


def is_on_session(hour_pt: int, minute_pt: int) -> bool:
    """Check if a PT time falls within the ON session (15:00 - 06:30)."""
    t = hour_pt * 60 + minute_pt
    return t >= _ON_START_MINUTES or t < _ON_END_MINUTES


def get_on_session_start(current_time_pt: datetime) -> datetime:
    """Get the start of the current ON session (15:00 PT) as a tz-aware datetime.

    If current time is after 15:00, session started today at 15:00.
    If current time is before 06:30, session started yesterday at 15:00.
    """
    from datetime import timedelta

    t = current_time_pt.hour * 60 + current_time_pt.minute
    if t >= _ON_START_MINUTES:
        # After 15:00 — session started today
        return current_time_pt.replace(hour=15, minute=0, second=0, microsecond=0)
    else:
        # Before 06:30 — session started yesterday at 15:00
        yesterday = current_time_pt - timedelta(days=1)
        return yesterday.replace(hour=15, minute=0, second=0, microsecond=0)
