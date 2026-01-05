"""
Data Router

Handles data quality checks, gap detection, and data management operations.
"""

import time
from datetime import date as dt_date

from fastapi import APIRouter, Depends

from repositories import Repositories
from utils.dependencies import get_db, get_repositories, get_trading_engine
from utils.exceptions import ServiceUnavailableError, ValidationError
from utils.logger import log_error

router = APIRouter(prefix="/data", tags=["Data"])


@router.get("/gap-analysis")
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
    from core.data_gap_detector import DataGapDetector

    try:
        start = dt_date.fromisoformat(start_date)
        end = dt_date.fromisoformat(end_date)
    except ValueError as e:
        raise ValidationError(f"Invalid date format: {e}", code="INVALID_DATE_FORMAT")

    try:
        detector = DataGapDetector(db)
        report = await detector.generate_gap_report(start, end, ticker)
        return report
    except Exception as e:
        log_error(f"Failed to check data gaps: {e}")
        raise ServiceUnavailableError(f"Failed to check data gaps: {e}", code="GAP_CHECK_FAILED")


@router.post("/reset")
async def reset_daily_data(
    timestamp: int,
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
):
    """
    Reset all trading data for today.

    Requires a Unix timestamp within 5 seconds of current time to prevent accidental resets.

    Usage: curl -X POST "http://localhost:8000/data/reset?timestamp=$(date +%s)"
    """
    # Validate timestamp is within 5 seconds
    current_time = int(time.time())
    if abs(current_time - timestamp) > 5:
        raise ValidationError(
            "Timestamp expired or invalid",
            code="INVALID_TIMESTAMP",
            details={"hint": f"Use current timestamp: {current_time}"},
        )

    # Delegate to repository
    result = await repos.data.reset_today_data(str(engine.tz))

    return {
        "status": "reset complete",
        **result,
    }
