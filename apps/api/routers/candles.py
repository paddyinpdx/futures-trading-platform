"""
Candles Router

Serves OHLC candle data aggregated from price ticks.
"""

from datetime import date

from fastapi import APIRouter, Depends, Query

from repositories.candles import CandleRepository
from schemas.responses import CandlesResponse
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
    Timestamps are in US/Eastern timezone.
    """
    repo = CandleRepository(db)
    rows = await repo.get_candles(ticker, target_date, interval)

    items = [
        {
            "time": row["time"],
            "open": float(str(row["open"])),
            "high": float(str(row["high"])),
            "low": float(str(row["low"])),
            "close": float(str(row["close"])),
            "volume": int(str(row["volume"])),
        }
        for row in rows
    ]

    return {"items": items, "count": len(items)}
