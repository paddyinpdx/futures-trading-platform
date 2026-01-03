"""
Gaps Router

Handles gap (Open and Gap) queries.
"""

from datetime import datetime
from fastapi import APIRouter, Depends

from repositories import Repositories
from utils.dependencies import get_repositories
from utils.exceptions import ValidationError

router = APIRouter(prefix="/gaps", tags=["Gaps"])


@router.get("/current")
async def get_current_gap(
    ticker: str = "SPX",
    repos: Repositories = Depends(get_repositories)
):
    """
    Get the current (unfilled) gap for a given ticker.
    Returns the most recent gap that hasn't been filled yet.
    """
    return await repos.gaps.get_current_gap(ticker)


@router.get("/today")
async def get_today_gap(
    ticker: str = "SPX",
    repos: Repositories = Depends(get_repositories)
):
    """
    Get today's gap for a given ticker (filled or unfilled).
    """
    return await repos.gaps.get_today_gap(ticker)


@router.get("/history")
async def get_gap_history(
    ticker: str = "SPX",
    start_date: str = None,
    end_date: str = None,
    limit: int = 30,
    repos: Repositories = Depends(get_repositories)
):
    """
    Get gap history for a given ticker.
    Optionally filter by date range in PT timezone.
    """
    # Parse dates if provided
    parsed_start = None
    parsed_end = None

    if start_date:
        try:
            parsed_start = datetime.strptime(start_date, "%Y-%m-%d").date()
        except ValueError:
            raise ValidationError(
                f"Invalid start_date format: {start_date}. Expected YYYY-MM-DD.",
                code="INVALID_DATE_FORMAT",
                details={"field": "start_date", "value": start_date}
            )

    if end_date:
        try:
            parsed_end = datetime.strptime(end_date, "%Y-%m-%d").date()
        except ValueError:
            raise ValidationError(
                f"Invalid end_date format: {end_date}. Expected YYYY-MM-DD.",
                code="INVALID_DATE_FORMAT",
                details={"field": "end_date", "value": end_date}
            )

    return await repos.gaps.get_history(ticker, parsed_start, parsed_end, limit)
