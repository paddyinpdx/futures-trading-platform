"""
Backtest Router

Handles backtesting operations for historical trading analysis.
"""

from fastapi import APIRouter, Depends, Query

from core import backtester
from schemas.backtest import BacktestRequest
from utils.dependencies import get_config, get_db, get_trading_engine

router = APIRouter(prefix="/backtest", tags=["Backtesting"])


@router.get("/available-dates")
async def get_backtest_available_dates(
    days: int = Query(default=60, ge=1, le=365, description="Number of days to look back"),
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
):
    """Get dates that have sufficient data for backtesting."""
    return await backtester.get_available_dates(db, engine.tz, days)


@router.post("")
async def backtest_day(
    body: BacktestRequest,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    config=Depends(get_config),
):
    """
    Backtest a single day or date range with alternate trading/trade_alert_qualification parameters.
    """
    # Convert Pydantic model to dict for backtester
    params = {}
    if body.date:
        params["date"] = body.date.isoformat()
    if body.date_range:
        params["date_range"] = {
            "start": body.date_range.start.isoformat(),
            "end": body.date_range.end.isoformat(),
        }
    params["persist"] = body.persist
    if body.trade_alert_qualification:
        params["trade_alert_qualification"] = body.trade_alert_qualification
    if body.mode:
        params["mode"] = body.mode

    return await backtester.run_single_day(params, db, engine, config)
