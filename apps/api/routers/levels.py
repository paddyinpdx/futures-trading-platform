"""
Levels Router

Handles key levels and zones queries.
"""

from datetime import datetime
from fastapi import APIRouter, Depends

from utils.dependencies import get_db

router = APIRouter(tags=["Levels"])


def normalize_ticker(ticker: str) -> str:
    """Strip '!' from ticker for consistent storage."""
    return ticker.replace("!", "")


@router.get("/levels/current")
async def get_current_levels(ticker: str = "SPX", db=Depends(get_db)):
    """
    Get the most recent value for each level for a given ticker.
    Returns one row per level name with the latest timestamp.
    """
    ticker = normalize_ticker(ticker)

    query = """
        SELECT DISTINCT ON (name)
            name,
            display_name,
            price,
            source,
            timestamp
        FROM levels
        WHERE ticker = $1
        ORDER BY name, timestamp DESC
    """
    levels = await db.fetch(query, ticker)

    # Add icons based on level name/source
    result = []
    for level in levels:
        level_dict = dict(level)
        # Determine icon based on source and name
        if level_dict["source"] == "MA":
            level_dict["icons"] = "📈"
        elif level_dict["source"] in ["RVW", "DVW"] or "vwap" in level_dict["name"].lower():
            level_dict["icons"] = "〰️"
        elif level_dict["source"] in ["KDL", "MPL"]:
            level_dict["icons"] = "📏"
        else:
            level_dict["icons"] = "📊"
        result.append(level_dict)

    return result


@router.get("/zones/current")
async def get_current_zones(
    ticker: str = "SPX",
    start_date: str = None,
    end_date: str = None,
    db=Depends(get_db)
):
    """
    Get zones for a given ticker that haven't been invalidated.
    Optionally filter by date range in PT timezone.
    """
    ticker = normalize_ticker(ticker)

    # Build WHERE clause
    where_conditions = ["ticker = $1", "invalidated_at IS NULL"]
    params = [ticker]
    param_idx = 2

    if start_date:
        where_conditions.append(f"DATE(timestamp AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}")
        params.append(datetime.strptime(start_date, "%Y-%m-%d").date())
        param_idx += 1

    if end_date:
        where_conditions.append(f"DATE(timestamp AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}")
        params.append(datetime.strptime(end_date, "%Y-%m-%d").date())
        param_idx += 1

    where_clause = " AND ".join(where_conditions)

    query = f"""
        SELECT
            name as zone_type,
            name as direction,
            top_price as top,
            bottom_price as bottom,
            timestamp,
            'zones' as source
        FROM zones
        WHERE {where_clause}
        ORDER BY timestamp DESC
    """
    zones = await db.fetch(query, *params)
    return [dict(z) for z in zones]
