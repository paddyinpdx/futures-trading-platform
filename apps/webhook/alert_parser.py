"""
Alert Parser - Minimal parser for webhook routing.

Extracts ticker and source from alert messages.
Alert type routing uses shared.get_alert_type.
Full parsing happens in the API after consuming from Redis.
"""

import re
from typing import Optional

_TVID_RE = re.compile(r"^\d{6}$")


def _normalize_ticker(ticker: str) -> str:
    """Normalize TradingView ticker: MES1! → MES, MNQ1! → MNQ, SPX → SPX."""
    stripped = ticker.replace("!", "")
    if stripped in ("MES1", "MNQ1"):
        return stripped[:-1]
    return stripped


def extract_ticker(message: str) -> Optional[str]:
    """
    Extract ticker from alert message.

    Returns:
        Ticker symbol (normalized: MES1! → MES, SPX → SPX)
    """
    if "|" not in message:
        # Try to find ticker in natural language message
        ticker_match = re.search(r"\b([A-Z]{2,4}\d?!?)\b", message)
        if ticker_match:
            return _normalize_ticker(ticker_match.group(1))
        return None

    parts = message.split("|")
    if len(parts) < 2:
        return None

    # If parts[1] is a 6-digit TVID, ticker is in parts[2]
    candidate = parts[1].strip()
    if len(parts) >= 3 and _TVID_RE.match(candidate):
        ticker = _normalize_ticker(parts[2].strip())
    else:
        ticker = _normalize_ticker(candidate)
    return ticker if ticker else None


def extract_source(message: str) -> Optional[str]:
    """
    Extract source prefix from alert message.

    Returns:
        Source prefix (e.g., "REV", "MA", "KDL")
    """
    if "|" not in message:
        return None

    parts = message.split("|")
    if not parts:
        return None

    return parts[0].strip().upper()
