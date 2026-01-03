"""
Reports Router

Handles daily reports and end-of-day operations.
"""

from datetime import date
from fastapi import APIRouter, Depends, Request

from utils.dependencies import get_db, get_trading_engine
from utils.logger import log_info
from utils.notify import notify
from utils.prices import get_current_spx_price

router = APIRouter(prefix="/reports", tags=["Reports"])


@router.get("")
async def get_available_reports(db=Depends(get_db)):
    """Get list of available report dates."""
    reports = await db.fetch("""
        SELECT report_date, total_trades, win_rate, total_pnl_dollars
        FROM daily_reports
        ORDER BY report_date DESC
        LIMIT 30
    """)
    return [dict(r) for r in reports]


@router.get("/daily")
async def get_report(report_date: str = None, engine=Depends(get_trading_engine)):
    """Get daily report."""
    rd = date.fromisoformat(report_date) if report_date else None
    return await engine.generate_daily_report(rd)


@router.post("/eod")
async def trigger_eod(request: Request, db=Depends(get_db), engine=Depends(get_trading_engine)):
    """Trigger end-of-day close."""
    data = {}
    try:
        data = await request.json()
    except:
        pass

    price = data.get("price")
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
