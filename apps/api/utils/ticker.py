"""
Ticker utilities.

Common ticker normalization functions used across the codebase.
"""

import re

# Known futures tickers: TradingView "1" suffix → standard CME symbol
_FUTURES_ALIASES = {"MES1": "MES", "MNQ1": "MNQ"}
_FUTURES_BASES = {"MES", "MNQ"}


def normalize_ticker(ticker: str) -> str:
    """
    Normalize ticker from TradingView format to standard CME format.

    MES1! → MES, MNQ1! → MNQ, SPX → SPX
    Raises ValueError for unexpected futures suffixes (e.g., MES2!).
    """
    stripped = ticker.replace("!", "")

    if stripped in _FUTURES_ALIASES:
        return _FUTURES_ALIASES[stripped]

    # Reject unexpected futures suffixes (MES2, MNQ3, etc.)
    match = re.match(r"^(MES|MNQ)(\d+)$", stripped)
    if match:
        raise ValueError(
            f"Unsupported futures contract suffix: {ticker}. Only front-month (1) is supported."
        )

    return stripped
