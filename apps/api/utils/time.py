"""Timezone-safe date utilities.

All functions use PT (America/Los_Angeles) as the canonical trading timezone.
Functions returning UTC datetimes are suffixed with _utc.

Use these instead of hand-rolling date math with pytz. In particular,
NEVER use ``datetime(year, month, day, tzinfo=pytz_tz)`` — pytz applies
a historical LMT offset instead of the correct DST-aware offset.
Always use ``tz.localize()`` or the helpers below.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta

import pytz

from constants.market import GLOBEX_MAINTENANCE_END, PT_TZ

# Re-export for discoverability (canonical home: constants/market.py)
from constants.market import date_to_utc_range  # noqa: F401

# Session boundary hour (3:00 PM PT — Globex restart)
_SESSION_HOUR = GLOBEX_MAINTENANCE_END.hour  # 15


def _market_always_open() -> bool:
    """KERYX_FAKE_BROKER=1 (local-dev/test sim) treats EVERY day — including the
    weekend Globex gap (Sat 3PM → Sun 3PM PT) — as a normal continuous session, so
    session math stays consistent at any wall-clock time/weekday. Without this, a
    fake-broker trade closed Sunday morning falls in the unassigned weekend gap and
    `/trades/closed` (session-scoped) can't see it. Mirrors the always-open shortcut
    in is_market_open(); prod (no flag) keeps the real Globex-reopen semantics.
    """
    return os.environ.get("KERYX_FAKE_BROKER") == "1"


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


# ---------------------------------------------------------------------------
# Session-boundary functions
# ---------------------------------------------------------------------------


def session_range_utc(trading_date: date) -> tuple[datetime, datetime]:
    """UTC range for a trading session: prev day 15:00 PT → trading_date 15:00 PT.

    When user selects "Jan 6", this returns (Jan 5 3PM PT as UTC, Jan 6 3PM PT as UTC).
    Handles DST by localizing each boundary independently.

    Sunday special case: Globex reopens Sunday 3PM PT, so Sunday maps to
    Sun 3PM PT → Mon 3PM PT (same session as Monday's trading date). Suppressed
    under KERYX_FAKE_BROKER (see _market_always_open) so the weekend gap is a
    normal Sat 3PM → Sun 3PM session for the local-dev/test sim.
    """
    if trading_date.weekday() == 6 and not _market_always_open():  # Sunday
        next_day = trading_date + timedelta(days=1)
        start_local = PT_TZ.localize(
            datetime(trading_date.year, trading_date.month, trading_date.day, _SESSION_HOUR, 0)
        )
        end_local = PT_TZ.localize(
            datetime(next_day.year, next_day.month, next_day.day, _SESSION_HOUR, 0)
        )
    else:
        prev_day = trading_date - timedelta(days=1)
        start_local = PT_TZ.localize(
            datetime(prev_day.year, prev_day.month, prev_day.day, _SESSION_HOUR, 0)
        )
        end_local = PT_TZ.localize(
            datetime(trading_date.year, trading_date.month, trading_date.day, _SESSION_HOUR, 0)
        )
    return (start_local.astimezone(pytz.utc), end_local.astimezone(pytz.utc))


def session_start_pt(trading_date: date) -> datetime:
    """3:00 PM PT on the day before trading_date. The ON session open.

    Sunday special case: session starts on Sunday itself (Globex reopen).
    Suppressed under KERYX_FAKE_BROKER (continuous weekend session for the sim).
    """
    if trading_date.weekday() == 6 and not _market_always_open():  # Sunday
        return PT_TZ.localize(
            datetime(trading_date.year, trading_date.month, trading_date.day, _SESSION_HOUR, 0)
        )
    prev_day = trading_date - timedelta(days=1)
    return PT_TZ.localize(datetime(prev_day.year, prev_day.month, prev_day.day, _SESSION_HOUR, 0))


def is_on_session(when: datetime | None = None) -> bool:
    """True when current wall-clock PT time is outside RTH (06:30-13:00 PT).

    Used to gate notifications that should only buzz the operator overnight,
    when they're not already watching the chart. Bypasses the fake-broker
    "always open" shortcut in ``is_market_open`` because that hides the
    actual ON/RTH boundary in local-dev fake-broker mode.

    Saturday returns True (off-hours fires still useful for backtests),
    weekends in prod just won't see live alerts.
    """
    pt = (when or now_pt()).astimezone(PT_TZ)
    minutes = pt.hour * 60 + pt.minute
    return minutes < 6 * 60 + 30 or minutes >= 13 * 60


def trading_date_for(dt: datetime) -> date:
    """Map a datetime to its trading date label.

    Before 15:00 PT → today's date (you're in today's session).
    At/after 15:00 PT → tomorrow's date (you're in tomorrow's ON session).
    """
    pt = dt.astimezone(PT_TZ)
    if pt.hour >= _SESSION_HOUR:
        return (pt + timedelta(days=1)).date()
    return pt.date()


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


def to_pt(dt: datetime) -> datetime:
    """Convert a timezone-aware datetime to PT."""
    return dt.astimezone(PT_TZ)


def is_inside_window(window: object | None, at: datetime | None = None) -> bool:
    """Is the given PT time inside the TimeWindow?

    `window` is typed as object to avoid importing schemas from a utils
    module; callers pass a TimeWindow (enabled / start "HH:MM" / end "HH:MM").
    Both bounds are inclusive. Disabled or missing windows return False.
    Wrapping windows (start > end, e.g. 15:00 -> 13:00) span midnight.
    """
    if window is None:
        return False
    enabled = bool(getattr(window, "enabled", False))
    if not enabled:
        return False
    start = getattr(window, "start", None)
    end = getattr(window, "end", None)
    start_min = _hhmm_to_minutes(start)
    end_min = _hhmm_to_minutes(end)
    if start_min is None or end_min is None:
        return False
    ref = (at or now_pt()).astimezone(PT_TZ)
    cur = ref.hour * 60 + ref.minute
    if start_min <= end_min:
        return start_min <= cur <= end_min
    return cur >= start_min or cur <= end_min


def _hhmm_to_minutes(value: object) -> int | None:
    """Parse an "HH:MM" string to minutes-since-midnight; None if malformed."""
    if not isinstance(value, str) or not value:
        return None
    parts = value.split(":")
    if len(parts) != 2:
        return None
    try:
        hh, mm = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return hh * 60 + mm


def filter_ticks_rth(
    ticks: list[tuple[datetime, float]],
    reference_time: datetime,
) -> list[tuple[datetime, float]]:
    """During RTH, filter ticks to only those after today's RTH open.

    During ON session (before RTH open), returns ticks unchanged.
    Prevents ON session data from polluting RTH-scoped analysis
    (different regime, different participants).
    """
    from constants.market import RTH_OPEN_TIME

    ref_pt = reference_time.astimezone(PT_TZ)
    if ref_pt.time() < RTH_OPEN_TIME:
        return ticks

    rth_open_pt = ref_pt.replace(
        hour=RTH_OPEN_TIME.hour, minute=RTH_OPEN_TIME.minute, second=0, microsecond=0
    )
    rth_open_utc = rth_open_pt.astimezone(pytz.UTC)
    return [(ts, p) for ts, p in ticks if ts >= rth_open_utc]
