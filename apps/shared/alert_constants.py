"""
Alert Constants - Shared alert type definitions.

Used by both the webhook (for routing) and the API (for parsing).

Alert Categories:
    - TRADE: Actionable alerts that may trigger trades (PWR, PIN, REV, REVM, MAC, FVGREV, BBREV variants)
    - CONTEXT: Market data used for trade qualification (KDL, VPL, MA, FVGNEW, FVGFILL, SUP, RES, etc.)
    - PROXIMITY: Informational alerts (unknown sources → level_alerts table)

Note: VREV and RCLM are also stored in trade_alerts (for TTS + Alerts-page
visibility) but can NEVER open trades. See TTS_ONLY_SOURCES in
services/data_availability.py.
"""

# Trade alert source prefixes - these generate actionable trade alerts
# Stored in trade_alerts table. All sources here EXCEPT those in
# TTS_ONLY_SOURCES (VREV, RCLM) may trigger trades when enabled on a profile.
TRADE_ALERT_SOURCES = {
    "PWR",
    "PIN",
    "VREV",  # TTS-only (see module docstring)
    "RCLM",  # TTS-only (see module docstring)
    "REV",
    "REVM",
    "MAC",
    "FVGREV",
    "BBREV_CROSS",
    "BBREV_CROSS_SPX",
    "BBREV_DIV_SPX",
}

# Context alert source prefixes - these provide market context data
# Used by TradeAlertQualifier to adjust confidence scores
# Stored in levels, zones, conditions, gaps tables
CONTEXT_ALERT_SOURCES = {
    "KDL",  # Key Daily Levels
    "VPL",  # Volume Profile Levels (POC, VAH, VAL)
    "FVGNEW",  # FVG new zone confirmed (fires mid-bar)
    "FVGFILL",  # FVG fill notification
    "SUP",  # S/R consolidation zone (support - breakout up)
    "RES",  # S/R consolidation zone (resistance - breakout down)
    "SUPFILL",  # S/R zone filled (support invalidated)
    "RESFILL",  # S/R zone filled (resistance invalidated)
    "MA",  # Moving Averages
    "RVW",  # Rolling VWAP
    "2DVW",  # 2-Day VWAP
    "PRICE",  # Price updates
}

# Backwards compatibility alias (will be removed in future)
LEVEL_ALERT_SOURCES = CONTEXT_ALERT_SOURCES


def get_alert_type(message: str) -> str:
    """
    Determine the alert category from message content.

    Args:
        message: Raw alert message from TradingView

    Returns:
        "trade" for trade alerts (REV, REVM, MAC, FVGREV)
        "context" for context alerts (KDL, VPL, MA, SUP, RES, etc.)
        "proximity" for unknown sources
    """
    if "|" not in message:
        # Non-pipe-delimited messages are treated as trade alerts
        # (natural language trade signals)
        return "trade"

    parts = message.split("|")
    if len(parts) < 2:
        return "proximity"

    source = parts[0].strip().upper()

    if source in TRADE_ALERT_SOURCES:
        return "trade"
    elif source in CONTEXT_ALERT_SOURCES:
        return "context"
    else:
        # Unknown source → proximity alert (informational)
        return "proximity"
