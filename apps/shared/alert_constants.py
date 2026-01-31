"""
Alert Constants - Shared alert type definitions.

Used by both the webhook (for routing) and the API (for parsing).

Alert Categories:
    - TRADE: Actionable alerts that may trigger trades (REV, REVM, MAC, ORB, FVGREV)
    - CONTEXT: Market data used for trade qualification (KDL, MPL, MA, etc.)
    - PROXIMITY: Informational alerts (unknown sources → level_alerts table)
"""

# Trade alert source prefixes - these generate actionable trade alerts
# Stored in trade_alerts table, may trigger trades
TRADE_ALERT_SOURCES = {"REV", "REVM", "MAC", "ORB", "FVGREV"}

# Context alert source prefixes - these provide market context data
# Used by TradeAlertQualifier to adjust confidence scores
# Stored in levels, zones, conditions, gaps tables
CONTEXT_ALERT_SOURCES = {
    "KDL",  # Key Daily Levels
    "MPL",  # Market Profile Levels
    "FVG",  # Fair Value Gap (single)
    "FVGACTIVE",  # FVG batch update
    "FVGFILL",  # FVG fill notification
    "MA",  # Moving Averages
    "RVW",  # Rolling VWAP
    "DVW",  # Daily VWAP
    "PRICE",  # Price updates
    "COND",  # Market conditions
    "CAG",  # Close and Gap
}

# Backwards compatibility alias (will be removed in future)
LEVEL_ALERT_SOURCES = CONTEXT_ALERT_SOURCES


def get_alert_type(message: str) -> str:
    """
    Determine the alert category from message content.

    Args:
        message: Raw alert message from TradingView

    Returns:
        "trade" for trade alerts (REV, REVM, MAC, ORB, FVGREV)
        "context" for context alerts (KDL, MPL, MA, etc.)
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
