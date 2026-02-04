"""
Levels Router

Handles key levels queries (static and dynamic price levels).
"""

from datetime import date
from typing import Optional, cast

from fastapi import APIRouter, Depends, Query

from domain.types import LevelDict
from repositories import Repositories
from schemas.responses import LevelsResponse
from utils.dependencies import get_repositories

router = APIRouter(prefix="/levels", tags=["Levels"])


def _add_icons(level: LevelDict) -> LevelDict:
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
    ticker: str = Query(..., description="Ticker symbol (e.g., MES1, MNQ1)"),
    target_date: Optional[date] = Query(
        default=None, alias="date", description="Filter to levels from specific date"
    ),
    repos: Repositories = Depends(get_repositories),
):
    """Most recent value for each level for a given ticker.

    If date is provided, returns levels from that specific date.
    Otherwise returns the overall most recent levels.
    """
    levels = await repos.levels.get_current_levels(ticker, target_date)
    items = [_add_icons(cast(LevelDict, dict(level))) for level in levels]
    return {"items": items, "count": len(items)}
