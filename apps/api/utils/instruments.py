"""
Instrument Configuration

Defines configuration for different tradeable instruments:
- Options (SPX, SPY): 0DTE options with Greeks, RTH only
- Futures (MES1, MNQ1): E-mini futures, 23-hour trading
- Stocks (future): Direct equity trading

This module provides helpers to determine instrument type and trading parameters.
"""

from datetime import datetime, time
from typing import Optional

import pytz

# Futures instrument configuration
FUTURES_CONFIG = {
    "MES1": {
        "symbol": "/MES",  # Schwab symbol
        "name": "Micro E-mini S&P 500",
        "contract_multiplier": 5,  # $5 per point
        "tick_size": 0.25,
    },
    "MNQ1": {
        "symbol": "/MNQ",  # Schwab symbol
        "name": "Micro E-mini Nasdaq-100",
        "contract_multiplier": 2,  # $2 per point
        "tick_size": 0.25,
    },
}

# Options instrument configuration
OPTIONS_CONFIG = {
    "SPX": {
        "symbol": "$SPX",
        "name": "S&P 500 Index",
        "contract_multiplier": 100,
        "strike_width": 5,
    },
    "SPY": {
        "symbol": "SPY",
        "name": "SPDR S&P 500 ETF",
        "contract_multiplier": 100,
        "strike_width": 1,
    },
}

# Market hours by instrument type (Pacific Time)
MARKET_HOURS = {
    "option": {
        "open": time(6, 30),  # 6:30 AM PT
        "close": time(13, 0),  # 1:00 PM PT (SPX 0DTE expiry)
    },
    "future": {
        # Futures trade 23 hours: Sunday 6pm PT to Friday 5pm PT
        # Closed: Friday 5pm - Sunday 6pm PT
        "open": time(18, 0),  # Sunday 6:00 PM PT
        "close": time(17, 0),  # Friday 5:00 PM PT
    },
}


def get_instrument_type(ticker: str) -> str:
    """
    Determine instrument type from ticker.

    Args:
        ticker: Symbol like SPX, SPY, MES1!, MNQ1!

    Returns:
        'option' for SPX/SPY, 'future' for MES1/MNQ1, 'stock' for others
    """
    # Normalize ticker (remove trailing !)
    normalized = ticker.rstrip("!")

    if normalized in FUTURES_CONFIG:
        return "future"
    if normalized in OPTIONS_CONFIG:
        return "option"

    # Default to stock for unknown tickers (Phase 2)
    return "stock"


def get_contract_multiplier(ticker: str) -> int:
    """
    Get contract multiplier for P&L calculation.

    Args:
        ticker: Symbol like SPX, MES1!

    Returns:
        Contract multiplier (5 for MES, 2 for MNQ, 100 for options, 1 for stocks)
    """
    normalized = ticker.rstrip("!")

    if normalized in FUTURES_CONFIG:
        return FUTURES_CONFIG[normalized]["contract_multiplier"]
    if normalized in OPTIONS_CONFIG:
        return OPTIONS_CONFIG[normalized]["contract_multiplier"]

    # Default for stocks
    return 1


def get_instrument_symbol(ticker: str) -> str:
    """
    Get broker symbol for the instrument.

    Args:
        ticker: Internal ticker like MES1!, SPX

    Returns:
        Broker symbol like /MES, $SPX
    """
    normalized = ticker.rstrip("!")

    if normalized in FUTURES_CONFIG:
        return FUTURES_CONFIG[normalized]["symbol"]
    if normalized in OPTIONS_CONFIG:
        return OPTIONS_CONFIG[normalized]["symbol"]

    # Return as-is for stocks
    return ticker


def is_futures_ticker(ticker: str) -> bool:
    """Check if ticker is a futures contract."""
    return ticker.rstrip("!") in FUTURES_CONFIG


def is_options_ticker(ticker: str) -> bool:
    """Check if ticker is an options underlying."""
    return ticker.rstrip("!") in OPTIONS_CONFIG


def get_valid_tickers() -> list[str]:
    """Get list of all valid tickers for trading."""
    return list(OPTIONS_CONFIG.keys()) + list(FUTURES_CONFIG.keys())


def normalize_ticker(ticker: str) -> str:
    """
    Normalize ticker to standard format.

    TradingView sends 'MES1!' but we store 'MES1'.
    """
    return ticker.rstrip("!")


def is_market_hours_for_ticker(
    ticker: str,
    check_time: Optional[datetime] = None,
    timezone: str = "America/Los_Angeles",
) -> bool:
    """
    Check if market is open for a given ticker.

    Options (SPX, SPY):
        - RTH only: 6:30 AM - 1:00 PM PT, Monday-Friday

    Futures (MES1, MNQ1):
        - 23-hour trading: Sunday 6pm PT to Friday 5pm PT
        - Closed: Friday 5pm - Sunday 6pm PT (weekend)

    Args:
        ticker: Symbol like SPX, MES1!, etc.
        check_time: Optional datetime to check. If None, uses current time.
        timezone: Timezone for hours (default: America/Los_Angeles)

    Returns:
        True if market is open for this ticker
    """
    tz = pytz.timezone(timezone)
    now = check_time if check_time else datetime.now(tz)

    # Ensure timezone-aware
    if now.tzinfo is None:
        now = tz.localize(now)

    instrument_type = get_instrument_type(ticker)
    weekday = now.weekday()  # Monday=0, Sunday=6
    current_time = now.time()

    if instrument_type == "option":
        # Options: RTH only, weekdays 6:30 AM - 1:00 PM PT
        if weekday >= 5:  # Saturday or Sunday
            return False
        hours = MARKET_HOURS["option"]
        return hours["open"] <= current_time < hours["close"]

    elif instrument_type == "future":
        # Futures: 23-hour trading, Sunday 6pm PT to Friday 5pm PT
        # Closed: Saturday all day, Sunday before 6pm, Friday after 5pm

        if weekday == 5:  # Saturday - always closed
            return False

        if weekday == 6:  # Sunday - open after 6pm
            return current_time >= time(18, 0)

        if weekday == 4:  # Friday - close at 5pm
            return current_time < time(17, 0)

        # Monday-Thursday: open 24 hours (technically closes briefly for maintenance)
        return True

    else:
        # Stocks (Phase 2): assume RTH like options for now
        if weekday >= 5:
            return False
        hours = MARKET_HOURS["option"]
        return hours["open"] <= current_time < hours["close"]
