"""TVID extraction utility for TradingView alert correlation."""

import re
from collections.abc import Sequence
from typing import Optional

from domain.types import ZoneLikeDict

# 6 = legacy intraday-seconds; 10 = date-time (zone + alert, yyMMddHHmm, v55+);
# 12 = transitional alert (v54 yyMMddHHmmss, still tolerated). Keep in sync with
# services/alerts/_parser.py:_TVID_RE.
_TVID_RE = re.compile(r"^(\d{6}|\d{10}|\d{12})$")


def extract_tvid(tv_alert_message: str) -> str:
    """Extract TVID from a pipe-delimited TV alert message. Returns '000000' if not found."""
    parts = tv_alert_message.split("|")
    if len(parts) >= 2 and _TVID_RE.match(parts[1]):
        return parts[1]
    return "000000"


def lookup_zone_tvid(level: str, price: float, zones: Sequence[ZoneLikeDict]) -> Optional[str]:
    """Look up zone TVID for an FVG boundary level name + price.

    Returns the TVID string, or None if not found/not an FVG level.
    """
    if not level.startswith("fvg_") or not zones:
        return None

    # Parse direction from level: fvg_{direction}_{edge}
    parts = level.split("_")
    if len(parts) < 3:
        return None
    direction = parts[1]  # "supply" or "demand"

    for zone in zones:
        zone_dir = zone.get("direction", zone.get("name", ""))
        if zone_dir != direction:
            continue
        zone_top = float(zone.get("top", zone.get("top_price", 0)))
        zone_bottom = float(zone.get("bottom", zone.get("bottom_price", 0)))
        if abs(price - zone_top) < 0.01 or abs(price - zone_bottom) < 0.01:
            # Prefer tvid column, fall back to parsing tv_alert_message
            tvid = zone.get("tvid")
            if isinstance(tvid, str) and tvid:
                return tvid
            msg = zone.get("tv_alert_message", "")
            if msg:
                parsed = extract_tvid(msg)
                if parsed != "000000":
                    return parsed
    return None
