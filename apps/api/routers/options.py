"""
Options Router

Handles option quotes and related queries.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query

from schemas.responses import OptionCacheStatusResponse, OptionQuotesResponse
from utils.dependencies import get_option_quotes_cache
from utils.exceptions import QuoteNotAvailableError
from utils.ticker import normalize_ticker

router = APIRouter(prefix="/options", tags=["Options"])


@router.get("/cache-status", response_model=OptionCacheStatusResponse)
async def get_cache_status(
    cache=Depends(get_option_quotes_cache),
) -> OptionCacheStatusResponse:
    """Get option quotes cache status for debugging."""
    status = cache.get("_status", {})
    spx_cache = cache.get("SPX", {})
    return {
        "status": status,
        "spx_bullish_strikes": len(spx_cache.get("bullish", {}).get("strikes", [])),
        "spx_bearish_strikes": len(spx_cache.get("bearish", {}).get("strikes", [])),
        "spx_bullish_last_update": spx_cache.get("bullish", {}).get("last_update"),
        "spx_bearish_last_update": spx_cache.get("bearish", {}).get("last_update"),
    }


@router.get("/quotes", response_model=OptionQuotesResponse)
async def get_option_quotes(
    ticker: str = Query(default="SPX", description="Ticker symbol (SPX, SPY)"),
    price: float = Query(default=None, description="Current underlying price (optional)"),
    direction: Literal["bullish", "bearish"] = Query(
        default="bullish", description="Trade direction"
    ),
    cache=Depends(get_option_quotes_cache),
) -> OptionQuotesResponse:
    """Get option quotes for ATM and nearby strikes from cache."""
    ticker = normalize_ticker(ticker)

    # Return cached data
    cache_data = cache.get(ticker, {}).get(direction, {})

    if not cache_data or not cache_data.get("strikes"):
        # Check status for specific error reason
        status = cache.get("_status", {})
        last_error = status.get("last_error")

        # Schwab-related errors should trigger re-auth prompt in frontend
        if last_error in ("schwab_unavailable", "schwab_no_price", "schwab_error"):
            raise QuoteNotAvailableError(
                symbol=ticker,
                reason=f"Schwab API issue ({last_error}) - check authentication",
                requires_reauth=True,
            )
        elif last_error == "outside_rth":
            raise QuoteNotAvailableError(symbol=ticker, reason="Outside regular trading hours")
        else:
            raise QuoteNotAvailableError(symbol=ticker, reason="No cached quotes available")

    return {
        "ticker": ticker,
        "underlying_price": cache_data.get("underlying_price"),
        "direction": direction,
        "contract_type": "CALL" if direction == "bullish" else "PUT",
        "atm_strike": cache_data.get("atm_strike"),
        "strikes": cache_data.get("strikes", []),
        "last_update": cache_data.get("last_update").isoformat()
        if cache_data.get("last_update")
        else None,
    }
