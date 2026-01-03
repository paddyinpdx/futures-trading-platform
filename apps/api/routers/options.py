"""
Options Router

Handles option quotes and related queries.
"""

from fastapi import APIRouter, Depends

from utils.dependencies import get_option_quotes_cache
from utils.exceptions import QuoteNotAvailableError

router = APIRouter(prefix="/options", tags=["Options"])


def normalize_ticker(ticker: str) -> str:
    """Strip '!' from ticker for consistent storage."""
    return ticker.replace("!", "")


@router.get("/quotes")
async def get_option_quotes(
    ticker: str = "SPX",
    price: float = None,
    direction: str = "bullish",
    cache=Depends(get_option_quotes_cache)
):
    """
    Get option quotes for ATM and ±2 strikes.

    Returns cached quotes updated every 30s by background scheduler.
    """
    ticker = normalize_ticker(ticker)

    # Return cached data
    cache_data = cache.get(ticker, {}).get(direction, {})

    if not cache_data or not cache_data.get("strikes"):
        raise QuoteNotAvailableError(
            symbol=ticker,
            reason="No cached quotes available"
        )

    return {
        "ticker": ticker,
        "underlying_price": cache_data.get("underlying_price"),
        "direction": direction,
        "contract_type": "CALL" if direction == "bullish" else "PUT",
        "atm_strike": cache_data.get("atm_strike"),
        "strikes": cache_data.get("strikes", []),
        "last_update": cache_data.get("last_update").isoformat() if cache_data.get("last_update") else None
    }
