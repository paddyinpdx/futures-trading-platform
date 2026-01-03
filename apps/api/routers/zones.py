"""
Zones Router

Handles FVG (Fair Value Gap) zones queries.
"""

from datetime import datetime
from fastapi import APIRouter, Depends

from utils.dependencies import get_db

router = APIRouter(prefix="/zones", tags=["Zones"])


def normalize_ticker(ticker: str) -> str:
    """Strip '!' from ticker for consistent storage."""
    return ticker.replace("!", "")


@router.get("/current")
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
        try:
            parsed_start = datetime.strptime(start_date, "%Y-%m-%d").date()
            where_conditions.append(f"DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}")
            params.append(parsed_start)
            param_idx += 1
        except ValueError:
            return {"error": f"Invalid start_date format: {start_date}. Expected YYYY-MM-DD."}

    if end_date:
        try:
            parsed_end = datetime.strptime(end_date, "%Y-%m-%d").date()
            where_conditions.append(f"DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}")
            params.append(parsed_end)
            param_idx += 1
        except ValueError:
            return {"error": f"Invalid end_date format: {end_date}. Expected YYYY-MM-DD."}

    where_clause = " AND ".join(where_conditions)

    query = f"""
        SELECT
            name as zone_type,
            name as direction,
            top_price as top,
            bottom_price as bottom,
            created_at,
            'zones' as source
        FROM zones
        WHERE {where_clause}
        ORDER BY created_at DESC
    """
    zones = await db.fetch(query, *params)
    return [dict(z) for z in zones]
