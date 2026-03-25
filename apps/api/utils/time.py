"""Timezone-safe date utilities.

All functions use PT (America/Los_Angeles) as the canonical trading timezone.
Functions returning UTC datetimes are suffixed with _utc.

Use these instead of hand-rolling date math with pytz. In particular,
NEVER use ``datetime(year, month, day, tzinfo=pytz_tz)`` — pytz applies
a historical LMT offset instead of the correct DST-aware offset.
Always use ``tz.localize()`` or the helpers below.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytz

from constants.market import PT_TZ

# Re-export for discoverability (canonical home: constants/market.py)
from constants.market import date_to_utc_range  # noqa: F401


def today_pt() -> date:
    """Current calendar date in PT."""
    return datetime.now(PT_TZ).date()


def now_pt() -> datetime:
    """Current time localized to PT."""
    return datetime.now(PT_TZ)


def today_start_utc() -> datetime:
    """Midnight of today in PT, as UTC. For day-scoped DB queries."""
    return date_to_utc_range(today_pt(), PT_TZ)[0]


def day_range_utc(target_date: date) -> tuple[datetime, datetime]:
    """(start, end) UTC range for a calendar date in PT.

    Returns (midnight_start_utc, midnight_end_utc) where both are
    properly DST-aware. Use for DB queries against timestamptz columns.
    """
    return date_to_utc_range(target_date, PT_TZ)


def midnight_pt(target_date: date) -> datetime:
    """Midnight of a date, localized to PT with correct DST offset."""
    return PT_TZ.localize(datetime(target_date.year, target_date.month, target_date.day))


def day_end_pt(target_date: date) -> datetime:
    """End of day (midnight of next day), localized to PT with correct DST offset."""
    next_day = target_date + timedelta(days=1)
    return PT_TZ.localize(datetime(next_day.year, next_day.month, next_day.day))


def to_utc(dt: datetime) -> datetime:
    """Convert a timezone-aware datetime to UTC."""
    return dt.astimezone(pytz.UTC)
