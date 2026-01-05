"""
Levels Router

Handles key levels queries (static and dynamic price levels).
"""

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from utils.dependencies import get_repositories

router = APIRouter(prefix="/levels", tags=["Levels"])


def _add_icons(level: dict) -> dict:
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


@router.get("/current")
async def get_current_levels(
    ticker: str = Query(default="SPX", description="Ticker symbol"),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get the most recent value for each level for a given ticker.
    Returns one row per level name with the latest timestamp.
    """
    levels = await repos.levels.get_current_levels(ticker)
    items = [_add_icons(level) for level in levels]
    return {"items": items, "count": len(items)}
