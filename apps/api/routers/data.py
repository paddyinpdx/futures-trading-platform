"""
Data Router

Handles data quality checks, gap detection, and data management operations.
"""

import time
import traceback
from datetime import date as dt_date
from datetime import datetime

from fastapi import APIRouter, Depends

from utils.dependencies import get_db, get_trading_engine
from utils.logger import log_error

router = APIRouter(prefix="/data", tags=["Data"])


@router.get("/gaps")
async def check_data_gaps(start_date: str, end_date: str, ticker: str = "SPX", db=Depends(get_db)):
    """
    Check for data gaps in the specified date range.

    Query params:
        start_date: Start date (YYYY-MM-DD)
        end_date: End date (YYYY-MM-DD)
        ticker: Symbol to check (default: SPX)

    Returns:
        {
            "status": "ok" | "warning" | "blocked",
            "message": "...",
            "summary": {"total_gaps": N, "critical": N, "warning": N, "info": N},
            "gaps": {
                "alerts": [...],
                "option_quotes": [...],
                "price_snapshots": [...],
                "levels": [...]
            }
        }
    """
    try:
        from core.data_gap_detector import DataGapDetector

        start = dt_date.fromisoformat(start_date)
        end = dt_date.fromisoformat(end_date)

        detector = DataGapDetector(db)
        report = await detector.generate_gap_report(start, end, ticker)

        return report

    except ValueError as e:
        return {"error": f"Invalid date format: {str(e)}"}
    except Exception as e:
        log_error(f"Failed to check data gaps: {e}")
        traceback.print_exc()
        return {"error": f"Failed to check data gaps: {str(e)}"}


@router.post("/reset")
async def reset_daily_data(timestamp: int, db=Depends(get_db), engine=Depends(get_trading_engine)):
    """
    Reset all trading data for today.

    Requires a Unix timestamp within 5 seconds of current time to prevent accidental resets.

    Usage: curl -X POST "http://localhost:8000/data/reset?timestamp=$(date +%s)"
    """
    # Validate timestamp is within 5 seconds
    current_time = int(time.time())
    if abs(current_time - timestamp) > 5:
        return {
            "error": "Timestamp expired or invalid",
            "hint": f"Use current timestamp: {current_time}",
        }

    # Get today's date in trading timezone
    tz = engine.tz
    today = datetime.now(tz).date()

    # Delete in order respecting foreign keys
    trades_deleted = await db.execute(
        """
        DELETE FROM trades
        WHERE DATE(opened_at AT TIME ZONE $1) = $2
    """,
        str(tz),
        today,
    )

    trade_alerts_deleted = await db.execute(
        """
        DELETE FROM trade_alerts
        WHERE DATE(created_at AT TIME ZONE $1) = $2
    """,
        str(tz),
        today,
    )

    level_alerts_deleted = await db.execute(
        """
        DELETE FROM level_alerts
        WHERE DATE(created_at AT TIME ZONE $1) = $2
    """,
        str(tz),
        today,
    )

    prices_deleted = await db.execute(
        """
        DELETE FROM underlying_prices
        WHERE DATE(created_at AT TIME ZONE $1) = $2
    """,
        str(tz),
        today,
    )

    levels_deleted = await db.execute(
        """
        DELETE FROM levels
        WHERE DATE(created_at AT TIME ZONE $1) = $2
    """,
        str(tz),
        today,
    )

    reports_deleted = await db.execute(
        """
        DELETE FROM daily_reports
        WHERE report_date = $1
    """,
        today,
    )

    return {
        "status": "reset complete",
        "date": today.isoformat(),
        "deleted": {
            "trades": trades_deleted,
            "trade_alerts": trade_alerts_deleted,
            "level_alerts": level_alerts_deleted,
            "prices": prices_deleted,
            "levels": levels_deleted,
            "reports": reports_deleted,
        },
    }
