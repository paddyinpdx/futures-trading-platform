"""
Gaps Router

Handles gap (Open and Gap) queries.
"""

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from schemas.responses import GapHistoryResponse
from utils.dependencies import get_repositories
from utils.validation import parse_date_param

router = APIRouter(prefix="/gaps", tags=["Gaps"])


@router.get("/current", summary="Current Gap")
async def get_current_gap(
    ticker: str = Query(..., description="Ticker symbol (e.g., SPX, MES1, SPY)"),
    repos: Repositories = Depends(get_repositories),
):
    """Current (unfilled) gap for a given ticker, or null if none."""
    return await repos.gaps.get_current_gap(ticker)


@router.get("/today", summary="Today's Gap")
async def get_today_gap(
    ticker: str = Query(..., description="Ticker symbol (e.g., SPX, MES1, SPY)"),
    repos: Repositories = Depends(get_repositories),
):
    """Today's gap for a given ticker (filled or unfilled), or null if none."""
    return await repos.gaps.get_today_gap(ticker)


@router.get("/history", response_model=GapHistoryResponse, summary="Gap History")
async def get_gap_history(
    ticker: str = Query(..., description="Ticker symbol (e.g., SPX, MES1, SPY)"),
    start_date: str = Query(default=None, description="Start date (YYYY-MM-DD) in PT"),
    end_date: str = Query(default=None, description="End date (YYYY-MM-DD) in PT"),
    limit: int = Query(default=30, ge=1, le=365, description="Maximum gaps to return"),
    repos: Repositories = Depends(get_repositories),
) -> GapHistoryResponse:
    """Gap history for a given ticker, optionally filtered by date range."""
    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    gaps = await repos.gaps.get_history(ticker, parsed_start, parsed_end, limit)
    return {"items": gaps, "count": len(gaps), "limit": limit}
