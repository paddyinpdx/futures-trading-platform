"""
Reports Router

Handles daily reports and end-of-day operations.
"""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from schemas.reports import EODTriggerRequest
from schemas.responses import AvailableReportsResponse, EODTriggerResponse
from utils.dependencies import get_db, get_repositories, get_trading_engine
from utils.exceptions import QuoteNotAvailableError, ValidationError
from utils.notify import notify
from utils.prices import get_current_spx_price

router = APIRouter(prefix="/reports", tags=["Reports"])


@router.get("", response_model=AvailableReportsResponse)
async def get_available_reports(
    limit: int = Query(default=30, ge=1, le=365, description="Maximum reports to return"),
    offset: int = Query(default=0, ge=0, description="Number of reports to skip"),
    repos: Repositories = Depends(get_repositories),
) -> AvailableReportsResponse:
    """Get list of available report dates."""
    reports = await repos.reports.get_available_reports(limit=limit, offset=offset)
    items = [dict(r) for r in reports]
    return {"items": items, "count": len(items), "limit": limit, "offset": offset}


@router.get("/daily")
async def get_report(report_date: str = None, engine=Depends(get_trading_engine)):
    """Get daily trading report for the specified or current date."""
    rd = None
    if report_date:
        try:
            rd = date.fromisoformat(report_date)
        except ValueError:
            raise ValidationError(
                f"Invalid date format: {report_date}. Expected YYYY-MM-DD.",
                code="INVALID_DATE_FORMAT",
            )
    return await engine.generate_daily_report(rd)


@router.post("/eod", response_model=EODTriggerResponse)
async def trigger_eod(
    body: Optional[EODTriggerRequest] = None,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
) -> EODTriggerResponse:
    """Trigger end-of-day close for all open positions."""
    price = body.price if body else None
    if not price:
        try:
            price = await get_current_spx_price(db, engine)
        except ValueError:
            raise QuoteNotAvailableError(symbol="SPX", reason="No price available for EOD")

    closed = await engine.close_all_eod(price)
    report = await engine.generate_daily_report()

    # Announce report via TTS
    if engine.config.get("announce_report", True):
        tts_text = engine.format_report_for_tts(report)
        notify(tts_text)

    return {"closed": len(closed), "report": report}
