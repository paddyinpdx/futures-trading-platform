"""
Candles Router

Serves OHLC candle data aggregated from price ticks.
Prices are adjusted to TV's back-adjusted frame for display alignment
with levels/zones (which are in TV frame after CSV backfill).
"""

from datetime import date

from fastapi import APIRouter, Depends, Query

from repositories.candles import CandleRepository
from schemas.responses import CandlesResponse
from services.price_fetch_service import get_price_fetch_service
from utils.dependencies import get_db

router = APIRouter(prefix="/candles", tags=["Candles"])


@router.get("/{ticker}", response_model=CandlesResponse, summary="Get OHLC Candles")
async def get_candles(
    ticker: str,
    target_date: date = Query(..., alias="date", description="Trading date (YYYY-MM-DD)"),
    interval: int = Query(default=5, description="Candle interval in minutes"),
    db=Depends(get_db),
):
    """Get OHLC candle data for a ticker on a given date.

    Aggregates price ticks into candles at the specified interval.
    Prices adjusted to TV's back-adjusted frame (0 offset for current contract).
    """
    repo = CandleRepository(db)
    rows = await repo.get_candles(ticker, target_date, interval)
    pfs = get_price_fetch_service()
    offset = await pfs.get_price_offset(ticker, target_date) if pfs else 0.0

    items = [
        {
            "time": row["time"],
            "open": float(str(row["open"])) + offset,
            "high": float(str(row["high"])) + offset,
            "low": float(str(row["low"])) + offset,
            "close": float(str(row["close"])) + offset,
            "volume": int(str(row["volume"])),
        }
        for row in rows
    ]

    return {"items": items, "count": len(items)}
