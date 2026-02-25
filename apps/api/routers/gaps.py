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


@router.get("/active", summary="Active Gaps")
async def get_active_gaps(
    repos: Repositories = Depends(get_repositories),
):
    """All active (unfilled) gaps across all tickers."""
    return await repos.gaps.get_active_gaps()


@router.get("/current", summary="Current Gap")
async def get_current_gap(
    ticker: str = Query(..., description="Ticker symbol (e.g., MES, MNQ)"),
    repos: Repositories = Depends(get_repositories),
):
    """Current (unfilled) gap for a given ticker, or null if none."""
    return await repos.gaps.get_current_gap(ticker)


@router.get("/history", response_model=GapHistoryResponse, summary="Gap History")
async def get_gap_history(
    ticker: str = Query(..., description="Ticker symbol (e.g., MES, MNQ)"),
    start_date: str = Query(default=None, description="Start date (YYYY-MM-DD) in PT"),
    end_date: str = Query(default=None, description="End date (YYYY-MM-DD) in PT"),
    limit: int = Query(default=30, ge=1, le=365, description="Maximum gaps to return"),
    repos: Repositories = Depends(get_repositories),
):
    """Gap history for a given ticker, optionally filtered by date range."""
    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    gaps = await repos.gaps.get_history(ticker, parsed_start, parsed_end, limit)
    return {"items": gaps, "count": len(gaps), "limit": limit}
