"""
Zones Router

Handles FVG (Fair Value Gap) zones queries.
"""

from fastapi import APIRouter, Body, Depends, Query

from repositories import Repositories
from schemas.responses import ZonesResponse
from utils.dependencies import get_repositories
from utils.validation import parse_date_param

router = APIRouter(prefix="/zones", tags=["Zones"])


@router.get("/current", response_model=ZonesResponse, summary="List Current Zones")
async def get_current_zones(
    ticker: str = Query(..., description="Ticker symbol (e.g., MES, MNQ)"),
    start_date: str = Query(default=None, description="Start date (YYYY-MM-DD) in PT"),
    end_date: str = Query(default=None, description="End date (YYYY-MM-DD) in PT"),
    include_invalidated: bool = Query(default=False, description="Include invalidated zones"),
    repos: Repositories = Depends(get_repositories),
):
    """Zones for a given ticker, optionally including invalidated ones."""
    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    zones = await repos.zones.get_current_zones(
        ticker, parsed_start, parsed_end, include_invalidated
    )
    return {"items": zones, "count": len(zones)}


@router.post("/by-tvids", response_model=ZonesResponse, summary="Get Zones by TVIDs")
async def get_zones_by_tvids(
    tvids: list[str] = Body(..., description="List of zone TVIDs to look up"),
    repos: Repositories = Depends(get_repositories),
):
    """Look up zones by their TVIDs (from tv_alert_message)."""
    zones = await repos.zones.get_zones_by_tvids(tvids)
    return {"items": zones, "count": len(zones)}
