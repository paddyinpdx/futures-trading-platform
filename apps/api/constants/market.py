"""
Market Constants

These are truly static values that never change - they're properties of the market.
Do NOT move these to config or database - they are constants by definition.

Regular trading hours: 6:30 AM - 1:00 PM PT (9:30 AM - 4:00 PM ET).
"""

from datetime import datetime, timedelta
from datetime import date as date_type
from datetime import time as time_type

import pytz

# Timezone constants — use these everywhere instead of hardcoded strings
TIMEZONE_PT = "America/Los_Angeles"
TIMEZONE_ET = "America/New_York"

# Pre-constructed pytz timezone objects
PT_TZ = pytz.timezone(TIMEZONE_PT)
ET_TZ = pytz.timezone(TIMEZONE_ET)

# Market hours (RTH) — string constants for config loaders
MARKET_OPEN = "06:30"  # 6:30 AM PT = 9:30 AM ET
MARKET_CLOSE = "13:00"  # 1:00 PM PT = 4:00 PM ET

# RTH hours as time objects (Pacific Time) — use these in code
RTH_OPEN_TIME = time_type(6, 30)
RTH_CLOSE_TIME = time_type(13, 0)

# Extended hours (futures only) — string constants for config loaders
MAINTENANCE_START = "14:15"  # 2:15 PM PT — CME maintenance window start
MAINTENANCE_END = "15:00"  # 3:00 PM PT — CME maintenance window end
EXTENDED_CLOSE_FRIDAY = "17:00"  # 5:00 PM PT — futures close Friday

# CME Globex session times as time objects (Pacific Time)
GLOBEX_SUNDAY_OPEN = time_type(15, 0)  # Sunday reopen
GLOBEX_MAINTENANCE_START = time_type(14, 15)  # Daily halt start
GLOBEX_MAINTENANCE_END = time_type(15, 0)  # Daily halt end
GLOBEX_FRIDAY_CLOSE = time_type(17, 0)  # Friday final close
FRIDAY_FLAT_TIME = time_type(13, 55)  # Go flat before weekend (5 min after RTH close)

# Pre-ON trade management window (when management.close_trades_before_on_session is on):
#   [PRE_ON_BE_WINDOW_START, PRE_ON_FLAT_TIME)  → best-effort move to BE on profit
#   [PRE_ON_FLAT_TIME, GLOBEX_MAINTENANCE_END)  → force close all remaining trades
PRE_ON_BE_WINDOW_START = RTH_CLOSE_TIME  # 13:00 PT
PRE_ON_FLAT_TIME = GLOBEX_MAINTENANCE_START  # 14:15 PT

# Minimum points in profit required before auto-moving stop to entry during pre-ON window.
# Scaled per-ticker so the rule has the same "noise headroom" on NQ as on ES.
PRE_ON_BE_BUFFER_POINTS: dict[str, float] = {
    "MES": 5.0,
    "MNQ": 12.5,
}

# Source families — sources that are considered equivalent for direction_change logic.
# POWER_FAMILY: sources emitted by indicators/power-move.pine that participate
# in same-family opposing-exit closes. PIN is a separate trade-opening source
# but is NOT in POWER_FAMILY — it has no mutual-exit relationship with PWR.
# VREV/RCLM are TTS-only (see TTS_ONLY_SOURCES in services/data_availability.py).
POWER_FAMILY: frozenset[str] = frozenset({"PWR"})

# Prevents opening trades that will be immediately closed by the monitoring
# CB on the first adverse tick (production incident 2026-04-07)
CB_ENTRY_BUFFER_FACTOR: float = 0.90


def is_bbrev_source(source: str | None) -> bool:
    """Check if a source is BBREV_CROSS."""
    return source is not None and source == "BBREV_CROSS"


def same_source_family(s1: str | None, s2: str | None) -> bool:
    """Check if two alert sources belong to the same source family."""
    if s1 in POWER_FAMILY and s2 in POWER_FAMILY:
        return True
    if is_bbrev_source(s1) and is_bbrev_source(s2):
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
