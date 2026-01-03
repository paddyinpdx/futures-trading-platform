"""
Backtest Router

Handles backtesting operations for historical trading analysis.
"""

from fastapi import APIRouter, Depends

from utils.dependencies import get_db, get_trading_engine, get_config
from core import backtester

router = APIRouter(prefix="/backtest", tags=["Backtesting"])


@router.get("/available-dates")
async def get_backtest_available_dates(
    days: int = 60,
    db=Depends(get_db),
    engine=Depends(get_trading_engine)
):
    """Get dates that have sufficient data for backtesting."""
    return await backtester.get_available_dates(db, engine.tz, days)


@router.post("")
async def backtest_day(
    params: dict,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    config=Depends(get_config)
):
    """
    Backtest a single day or date range with alternate trading/signal_qualification parameters.

    Params:
        date: Single date (YYYY-MM-DD)
        date_range: {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}
        persist: What to save to database - "none" (default), "confidences", "trades", "all"
        signal_qualification: Override qualification config
        mode: Trading mode (scalper, runner, trailing, aggressive)
    """
    return await backtester.run_single_day(params, db, engine, config)
