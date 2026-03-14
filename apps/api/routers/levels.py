"""
Levels Router

Handles key levels queries (static and dynamic price levels).
Intraday MA levels (D8EMA, 5m8EMA, etc.) are computed from price data on-the-fly.
VWAPs are streamed from TradingView and stored in DB.
"""

from datetime import date
from typing import Optional, cast

from fastapi import APIRouter, Depends, Query

from domain.types import LevelDict
from repositories import Repositories
from schemas.responses import LevelsResponse
from utils.dependencies import get_repositories
from utils.validation import parse_date_param

router = APIRouter(prefix="/levels", tags=["Levels"])


def _add_icons(level: LevelDict) -> LevelDict:
    """Add icons based on level name/source."""
    if level["source"] == "MA":
        level["icons"] = "📈"
    elif level["source"] in ["RVW", "2DVW"] or "vwap" in level["name"].lower():
        level["icons"] = "〰️"
    elif level["source"] in ["KDL", "VPL"]:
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

    Intraday MA levels are computed from price data on-the-fly.
    VWAPs come from DB (streamed from TradingView).
    """
    levels = await repos.levels.get_current_levels(ticker, target_date)

    # Compute fresh MA levels from price data
    from context.time import compute_ma_levels_for_date

    effective_date = target_date or date.today()
    computed = await compute_ma_levels_for_date(repos.db, ticker, effective_date)
    computed_names = {c["name"] for c in computed}

    # Keep DB levels unless they were successfully replaced by a fresh computation
    items = [
        _add_icons(cast(LevelDict, dict(level)))
        for level in levels
        if level["name"] not in computed_names
    ]

    # Add freshly computed levels
    for level in computed:
        items.append(_add_icons(cast(LevelDict, level)))

    return {"items": items, "count": len(items)}


@router.get("/time-series", summary="Level Time Series")
async def get_level_time_series(
    ticker: str = Query(..., description="Ticker symbol"),
    date: str = Query(..., description="Date (YYYY-MM-DD)"),
    names: str = Query(..., description="Comma-separated level names (e.g., rvw_d,2dvw)"),
    repos: Repositories = Depends(get_repositories),
):
    """Get the full time series for specific levels on a date (PT timezone)."""
    parsed_date = parse_date_param(date, "date")
    if not parsed_date:
        return {"items": [], "count": 0}
    name_list = [n.strip() for n in names.split(",") if n.strip()]
    rows = await repos.levels.get_level_time_series(ticker, name_list, parsed_date)
    return {"items": rows, "count": len(rows)}
