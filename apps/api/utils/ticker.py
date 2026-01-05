"""
Ticker utilities.

Common ticker normalization functions used across the codebase.
"""


def normalize_ticker(ticker: str) -> str:
    """
    Strip '!' suffix from TradingView tickers.

    TradingView uses '!' suffix for some tickers (e.g., 'SPX!').
    This normalizes them to standard format for storage and queries.

    Args:
        ticker: Ticker symbol, possibly with '!' suffix

    Returns:
        Normalized ticker without '!' suffix
    """
    return ticker.replace("!", "")
