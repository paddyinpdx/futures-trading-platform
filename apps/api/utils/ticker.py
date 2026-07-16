"""
Ticker utilities.

Common ticker normalization functions used across the codebase.
"""

import re

# Known futures tickers: TradingView "1" suffix → standard CME symbol
_FUTURES_ALIASES = {"MES1": "MES", "MNQ1": "MNQ"}
_FUTURES_BASES = {"MES", "MNQ"}

# The instruments Keryx actively trades. A manual (sourceless) TV alert on any
# OTHER symbol auto-escalates to a P1 push (handlers/alerts.py) so off-instrument
# alerts don't need a hand-typed "P1" tag.
PRIMARY_TICKERS: frozenset[str] = frozenset({"MES", "MNQ", "SPX"})

# Leading symbol token TradingView prepends to a natural-language alert (e.g.
# "MNQ1! …", "NVDA …"). Anchored to the START so a mid-message uppercase word
# ("Pending FVGREV …", "VAL", "POC") is never mistaken for the sending symbol.
_MSG_TICKER_RE = re.compile(r"^\s*([A-Z]{2,4}\d?!?)(?=\s|$|[^0-9A-Za-z])")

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

    match = _SPECIFIC_CONTRACT_RE.match(stripped)
    if match:
        return match.group(1)  # Return base ticker (MNQ, MES)

    match = re.match(r"^(MES|MNQ)(\d+)$", stripped)
    if match:
        raise ValueError(
            f"Unsupported futures contract suffix: {ticker}. Only front-month (1) is supported."
        )

    return stripped


def extract_message_ticker(message: str) -> str:
    """Best-effort base ticker from a plain-text (sourceless) alert — the leading
    symbol token TradingView prepends (e.g. "MNQ1! …" → "MNQ", "NVDA …" → "NVDA").
    Returns "" when no symbol-like token is present or it isn't a valid ticker.
    Mirrors the webhook's routing-time extraction so both agree on the sender."""
    match = _MSG_TICKER_RE.search(message)
    if not match:
        return ""
    try:
        return normalize_ticker(match.group(1))
    except ValueError:
        return ""


def native_ticker_allowed(cfg_ticker: str, ticker: str) -> bool:
    """Whether a native detector configured for `cfg_ticker` (MES / MNQ / both) should run on the
    already-normalized `ticker` of an incoming price tick. Shared by the confluence and scenario
    detectors, which use the same three-value ticker model."""
    if cfg_ticker.lower() == "both":
        return ticker in _FUTURES_BASES
    return normalize_ticker(cfg_ticker) == ticker
