"""
Reports Router

Handles daily reports and end-of-day operations.
"""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from repositories import Repositories
from schemas.reports import EODTriggerRequest
from utils.dependencies import get_db, get_trading_engine, get_repositories
from utils.notify import notify
from utils.prices import get_current_spx_price

router = APIRouter(prefix="/reports", tags=["Reports"])


@router.get("")
async def get_available_reports(repos: Repositories = Depends(get_repositories)):
    """Get list of available report dates."""
    reports = await repos.reports.get_available_reports()
    return [dict(r) for r in reports]


@router.get("/daily")
async def get_report(report_date: str = None, engine=Depends(get_trading_engine)):
    """Get daily report."""
    rd = None
    if report_date:
        try:
            rd = date.fromisoformat(report_date)
        except ValueError:
            raise HTTPException(
                status_code=400, detail=f"Invalid date format: {report_date}. Expected YYYY-MM-DD."
            )
    return await engine.generate_daily_report(rd)


@router.post("/eod")
async def trigger_eod(
    body: Optional[EODTriggerRequest] = None,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
):
    """Trigger end-of-day close."""
    price = body.price if body else None
    if not price:
        try:
            price = await get_current_spx_price(db, engine)
        except ValueError:
            return {"error": "No price available"}

    closed = await engine.close_all_eod(price)
    report = await engine.generate_daily_report()

    # Announce report via TTS
    if engine.config.get("announce_report", True):
        tts_text = engine.format_report_for_tts(report)
        notify(tts_text)

    return {"closed": len(closed), "report": report}
