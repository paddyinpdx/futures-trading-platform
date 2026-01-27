"""
Levels Router

Handles key levels queries (static and dynamic price levels).
"""

from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from schemas.responses import LevelsResponse
from utils.dependencies import get_repositories

router = APIRouter(prefix="/levels", tags=["Levels"])


def _add_icons(level: dict[str, Any]) -> dict[str, Any]:
    """Add icons based on level name/source."""
    if level["source"] == "MA":
        level["icons"] = "📈"
    elif level["source"] in ["RVW", "DVW"] or "vwap" in level["name"].lower():
        level["icons"] = "〰️"
    elif level["source"] in ["KDL", "MPL"]:
        level["icons"] = "📏"
    else:
        level["icons"] = "📊"
    return level


@router.get("/current", response_model=LevelsResponse, summary="List Latest Levels")
async def get_current_levels(
    ticker: str = Query(..., description="Ticker symbol (e.g., SPX, MES1, SPY)"),
    target_date: Optional[date] = Query(
        default=None, alias="date", description="Filter to levels from specific date"
    ),
    repos: Repositories = Depends(get_repositories),
) -> LevelsResponse:
    """Most recent value for each level for a given ticker.

    If date is provided, returns levels from that specific date.
    Otherwise returns the overall most recent levels.
    """
    levels = await repos.levels.get_current_levels(ticker, target_date)
    items = [_add_icons(level) for level in levels]
    return {"items": items, "count": len(items)}
