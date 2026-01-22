"""
Alert Constants - Shared alert type definitions.

Used by both the webhook (for routing) and the API (for parsing).
"""

# Trade alert source prefixes - these generate actionable trade signals
# Routed to alerts:trade Redis stream
TRADE_ALERT_SOURCES = {"REV", "REVM", "MAC"}

# Level alert source prefixes - these are informational/data updates
# Routed to alerts:level Redis stream
LEVEL_ALERT_SOURCES = {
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
    "STATIC",  # Legacy static levels
    "DYNAMIC",  # Legacy dynamic levels
}


def get_alert_type(message: str) -> str:
    """
    Determine if alert is a trade alert or level alert.

    Args:
        message: Raw alert message from TradingView

    Returns:
        "trade" for trade alerts (REV, REVM, MAC)
        "level" for level alerts (KDL, MPL, MA, etc.)
        "unknown" if cannot determine
    """
    if "|" not in message:
        # Non-pipe-delimited messages are treated as trade alerts
        # (natural language trade signals)
        return "trade"

    parts = message.split("|")
    if len(parts) < 2:
        return "unknown"

    source = parts[0].strip().upper()

    if source in TRADE_ALERT_SOURCES:
        return "trade"
    elif source in LEVEL_ALERT_SOURCES:
        return "level"
    else:
        # Unknown source, default to level to avoid losing data
        return "level"
