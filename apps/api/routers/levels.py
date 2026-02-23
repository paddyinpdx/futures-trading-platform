"""
Levels Router

Handles key levels queries (static and dynamic price levels).
MA levels are computed from price data on-the-fly, not from DB.
"""

from datetime import date
from typing import Optional, cast

from fastapi import APIRouter, Depends, Query

from constants.levels import COMPUTED_VWAP_LEVELS
from domain.types import LevelDict
from repositories import Repositories
from schemas.responses import LevelsResponse
from utils.dependencies import get_repositories

router = APIRouter(prefix="/levels", tags=["Levels"])

# MA level names — these are computed from price data, not stored in DB
_MA_LEVEL_NAMES = frozenset(
    {
        "5m8EMA",
        "5m21EMA",
        "15m800EMA",
        "15m150SMA",
        "1m50SMA",
        "1m200SMA",
        "D8EMA",
        "D21EMA",
        "D50SMA",
        "D200SMA",
    }
)

# All computed level names — replaced by on-the-fly computation
_COMPUTED_LEVEL_NAMES = _MA_LEVEL_NAMES | COMPUTED_VWAP_LEVELS


def _add_icons(level: LevelDict) -> LevelDict:
    """Add icons based on level name/source."""
    if level["source"] == "MA":
        level["icons"] = "📈"
    elif level["source"] in ["RVW", "2DVW"] or "vwap" in level["name"].lower():
        level["icons"] = "〰️"
    elif level["source"] in ["KDL", "POC"]:
        level["icons"] = "📏"
    else:
        level["icons"] = "📊"
    return level


@router.get("/current", response_model=LevelsResponse, summary="List Latest Levels")
async def get_current_levels(
    ticker: str = Query(..., description="Ticker symbol (e.g., MES, MNQ)"),
    target_date: Optional[date] = Query(
        default=None, alias="date", description="Filter to levels from specific date"
    ),
    repos: Repositories = Depends(get_repositories),
):
    """Most recent value for each level for a given ticker.

    If date is provided, returns levels from that specific date.
    Otherwise returns the overall most recent levels.

    MA levels are computed from price data on-the-fly (not from DB).
    """
    levels = await repos.levels.get_current_levels(ticker, target_date)
    # Filter out any stale computed levels from DB — they'll be replaced by fresh ones
    items = [
        _add_icons(cast(LevelDict, dict(level)))
        for level in levels
        if level["name"] not in _COMPUTED_LEVEL_NAMES
    ]

    # Compute MA levels from price data
    from context.time import compute_ma_levels_for_date

    effective_date = target_date or date.today()
    computed_mas = await compute_ma_levels_for_date(repos.db, ticker, effective_date)
    for ma in computed_mas:
        ma_dict = cast(LevelDict, ma)
        items.append(_add_icons(ma_dict))

    return {"items": items, "count": len(items)}
