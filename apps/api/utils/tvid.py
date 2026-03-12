"""TVID extraction utility for TradingView alert correlation."""

import re


def extract_tvid(tv_alert_message: str) -> str:
    """Extract TVID from a pipe-delimited TV alert message. Returns '000000' if not found."""
    parts = tv_alert_message.split("|")
    if len(parts) >= 2 and re.match(r"^\d{6}$", parts[1]):
        return parts[1]
    return "000000"
