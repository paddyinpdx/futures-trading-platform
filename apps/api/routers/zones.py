"""
Zones Router

Handles FVG (Fair Value Gap) zones queries.
"""

from datetime import datetime
from fastapi import APIRouter, Depends

from repositories import Repositories
from utils.dependencies import get_repositories
from utils.exceptions import ValidationError

router = APIRouter(prefix="/zones", tags=["Zones"])


@router.get("/current")
async def get_current_zones(
    ticker: str = "SPX",
    start_date: str = None,
    end_date: str = None,
    repos: Repositories = Depends(get_repositories),
):
    """
    Get zones for a given ticker that haven't been invalidated.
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
                details={"field": "start_date", "value": start_date},
            )

    if end_date:
        try:
            parsed_end = datetime.strptime(end_date, "%Y-%m-%d").date()
        except ValueError:
            raise ValidationError(
                f"Invalid end_date format: {end_date}. Expected YYYY-MM-DD.",
                code="INVALID_DATE_FORMAT",
                details={"field": "end_date", "value": end_date},
            )

    return await repos.zones.get_current_zones(ticker, parsed_start, parsed_end)
