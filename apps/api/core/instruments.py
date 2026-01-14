"""
Instrument Family Mappings for Keryx

Defines relationships between instruments that track the same underlying index.
Used for backtesting to allow signals from one instrument (e.g., SPX) to be
traded on another correlated instrument (e.g., MES1 futures).

Key concepts:
- Family: Group of instruments tracking the same underlying (e.g., S&P 500)
- Leader: Primary instrument for signals within a family (e.g., SPX)
- Members: All instruments in the family that can share signals
"""

from typing import Optional

# Instrument family definitions
# Each family has a leader (signal source) and members (tradeable instruments)
INSTRUMENT_FAMILIES = {
    "SPX": {
        "name": "S&P 500",
        "leader": "SPX",
        "members": {"SPX", "SPY", "ES", "MES1", "/ES", "/MES", "ES1", "MES"},
        "futures_multiplier": {
            "MES1": 5,
            "MES": 5,
            "/MES": 5,
            "ES1": 50,
            "ES": 50,
            "/ES": 50,
        },
    },
    "NDX": {
        "name": "NASDAQ 100",
        "leader": "NQ",
        "members": {"NQ", "QQQ", "MNQ", "MNQ1", "/NQ", "/MNQ"},
        "futures_multiplier": {
            "MNQ1": 2,
            "MNQ": 2,
            "/MNQ": 2,
            "NQ": 20,
            "/NQ": 20,
        },
    },
}


def get_family(ticker: str) -> Optional[dict]:
    """
    Get family info for a ticker.

    Args:
        ticker: Instrument ticker symbol

    Returns:
        Family dict with name, leader, members, futures_multiplier
        or None if ticker not in any family
    """
    for family in INSTRUMENT_FAMILIES.values():
        if ticker in family["members"]:
            return family
    return None


def get_family_name(ticker: str) -> Optional[str]:
    """
    Get the family name for a ticker.

    Args:
        ticker: Instrument ticker symbol

    Returns:
        Family name (e.g., "S&P 500") or None
    """
    family = get_family(ticker)
    return family["name"] if family else None


def get_signal_ticker(ticker: str) -> str:
    """
    Get the signal source ticker (family leader) for a trade ticker.

    For instruments in a family, returns the family leader (e.g., SPX).
    For unknown instruments, returns the ticker itself.

    Args:
        ticker: Trade instrument ticker

    Returns:
        Signal source ticker (family leader or original ticker)
    """
    family = get_family(ticker)
    if family:
        return family["leader"]
    return ticker


def are_same_family(ticker1: str, ticker2: str) -> bool:
    """
    Check if two tickers are in the same instrument family.

    Args:
        ticker1: First ticker
        ticker2: Second ticker

    Returns:
        True if both tickers are in the same family
    """
    family1 = get_family(ticker1)
    family2 = get_family(ticker2)

    if family1 is None or family2 is None:
        return False

    return family1["leader"] == family2["leader"]


def get_futures_multiplier(ticker: str) -> Optional[int]:
    """
    Get contract multiplier for a futures ticker.

    Args:
        ticker: Futures ticker symbol

    Returns:
        Multiplier (e.g., 5 for MES1, 50 for ES) or None if not a futures ticker
    """
    family = get_family(ticker)
    if family:
        return family["futures_multiplier"].get(ticker)
    return None


def is_futures_ticker(ticker: str) -> bool:
    """
    Check if a ticker is a futures instrument.

    Args:
        ticker: Ticker symbol

    Returns:
        True if ticker is a futures instrument
    """
    return get_futures_multiplier(ticker) is not None


def validate_instrument_mapping(trade_ticker: str, signal_ticker: str) -> tuple[bool, str]:
    """
    Validate that a signal_ticker can be used for trade_ticker.

    Args:
        trade_ticker: Ticker to trade
        signal_ticker: Ticker for signal source

    Returns:
        (is_valid, error_message) tuple
    """
    if not are_same_family(trade_ticker, signal_ticker):
        trade_family = get_family_name(trade_ticker) or "unknown"
        signal_family = get_family_name(signal_ticker) or "unknown"
        return (
            False,
            f"Cannot use {signal_ticker} signals for {trade_ticker}: "
            f"{signal_ticker} ({signal_family}) and {trade_ticker} ({trade_family}) "
            f"are not in the same instrument family",
        )
    return True, ""
