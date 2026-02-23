"""
Market Constants

These are truly static values that never change - they're properties of the market.
Do NOT move these to config or database - they are constants by definition.

Regular trading hours: 6:30 AM - 1:00 PM PT (9:30 AM - 4:00 PM ET).
"""

from datetime import datetime, timedelta
from datetime import date as date_type

import pytz

# Timezone constants — use these everywhere instead of hardcoded strings
TIMEZONE_PT = "America/Los_Angeles"
TIMEZONE_ET = "America/New_York"

# Pre-constructed pytz timezone objects
PT_TZ = pytz.timezone(TIMEZONE_PT)
ET_TZ = pytz.timezone(TIMEZONE_ET)

# Market hours (RTH)
MARKET_OPEN = "06:30"  # 6:30 AM PT = 9:30 AM ET
MARKET_CLOSE = "13:00"  # 1:00 PM PT = 4:00 PM ET

# Extended hours (futures only)
MAINTENANCE_START = "14:15"  # 2:15 PM PT — CME maintenance window start
MAINTENANCE_END = "15:00"  # 3:00 PM PT — CME maintenance window end
EXTENDED_CLOSE_FRIDAY = "17:00"  # 5:00 PM PT — futures close Friday

# Source families — sources that are considered equivalent for direction_change logic.
# When only_close_rev_on_dir_change is enabled, a new trade only closes opposing
# trades from the same source family.
REV_FAMILY: frozenset[str] = frozenset({"REV", "REVM"})


def same_source_family(s1: str | None, s2: str | None) -> bool:
    """Check if two alert sources belong to the same source family."""
    if s1 in REV_FAMILY and s2 in REV_FAMILY:
        return True
    return s1 == s2


def date_to_utc_range(
    target_date: date_type,
    tz: pytz.BaseTzInfo,
) -> tuple[datetime, datetime]:
    """
    Convert a date in a given timezone to a UTC timestamp range.

    Returns (start_utc, end_utc) where:
    - start_utc = midnight of target_date in tz, converted to UTC
    - end_utc = midnight of target_date + 1 day in tz, converted to UTC

    This allows replacing ``DATE(col AT TIME ZONE tz) = target_date``
    with ``col >= start_utc AND col < end_utc``, enabling index usage.

    Handles DST transitions correctly by localizing each midnight separately.
    """
    start_local = tz.localize(datetime(target_date.year, target_date.month, target_date.day))
    next_day = target_date + timedelta(days=1)
    end_local = tz.localize(datetime(next_day.year, next_day.month, next_day.day))
    return (
        start_local.astimezone(pytz.utc),
        end_local.astimezone(pytz.utc),
    )
