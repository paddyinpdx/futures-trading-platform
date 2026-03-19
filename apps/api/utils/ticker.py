"""
Ticker utilities.

Common ticker normalization functions used across the codebase.
"""

import re

# Known futures tickers: TradingView "1" suffix → standard CME symbol
_FUTURES_ALIASES = {"MES1": "MES", "MNQ1": "MNQ"}
_FUTURES_BASES = {"MES", "MNQ"}

# Specific contract months: MNQM2026, MESH26, MESU6, etc.
_SPECIFIC_CONTRACT_RE = re.compile(r"^(MES|MNQ)([HMUZ])(\d{1,4})$")


def normalize_ticker(ticker: str) -> str:
    """
    Normalize ticker from TradingView format to standard CME format.

    MES1! → MES, MNQ1! → MNQ, SPX → SPX
    MNQM2026! → MNQ, MESH26! → MES (specific contract → base ticker)
    Raises ValueError for unexpected futures suffixes (e.g., MES2!).
    """
    stripped = ticker.replace("!", "")

    if stripped in _FUTURES_ALIASES:
        return _FUTURES_ALIASES[stripped]

    # Accept specific contract months: MNQM2026, MESH26, MESU6, etc.
    match = _SPECIFIC_CONTRACT_RE.match(stripped)
    if match:
        return match.group(1)  # Return base ticker (MNQ, MES)

    # Reject unexpected futures suffixes (MES2, MNQ3, etc.)
    match = re.match(r"^(MES|MNQ)(\d+)$", stripped)
    if match:
        raise ValueError(
            f"Unsupported futures contract suffix: {ticker}. Only front-month (1) is supported."
        )

    return stripped
