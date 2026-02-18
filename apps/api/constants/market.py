"""
Market Constants

These are truly static values that never change - they're properties of the market.
Do NOT move these to config or database - they are constants by definition.

Regular trading hours: 6:30 AM - 1:00 PM PT (9:30 AM - 4:00 PM ET).
"""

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
