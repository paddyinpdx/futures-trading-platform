"""
Zones Router

Handles FVG (Fair Value Gap) zones queries.
"""

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from utils.dependencies import get_repositories
from utils.validation import parse_date_param

router = APIRouter(prefix="/zones", tags=["Zones"])


@router.get("/current")
async def get_current_zones(
    ticker: str = Query(default="SPX", description="Ticker symbol"),
    start_date: str = Query(default=None, description="Start date (YYYY-MM-DD) in PT"),
    end_date: str = Query(default=None, description="End date (YYYY-MM-DD) in PT"),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get zones for a given ticker that haven't been invalidated.
    Optionally filter by date range in PT timezone.
    """
    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    zones = await repos.zones.get_current_zones(ticker, parsed_start, parsed_end)
    return {"items": zones, "count": len(zones)}
