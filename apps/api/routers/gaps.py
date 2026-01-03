"""
Gaps Router

Handles gap (Open and Gap) queries.
"""

from datetime import datetime
from fastapi import APIRouter, Depends

from utils.dependencies import get_db

router = APIRouter(prefix="/gaps", tags=["Gaps"])


def normalize_ticker(ticker: str) -> str:
    """Strip '!' from ticker for consistent storage."""
    return ticker.replace("!", "")


@router.get("/current")
async def get_current_gap(ticker: str = "SPX", db=Depends(get_db)):
    """
    Get the current (unfilled) gap for a given ticker.
    Returns the most recent gap that hasn't been filled yet.
    """
    ticker = normalize_ticker(ticker)

    query = """
        SELECT
            id,
            ticker,
            distance,
            direction,
            fill_price,
            created_at
        FROM gaps
        WHERE ticker = $1 AND filled_at IS NULL
        ORDER BY created_at DESC
        LIMIT 1
    """
    gap = await db.fetchrow(query, ticker)

    if not gap:
        return None

    return dict(gap)


@router.get("/today")
async def get_today_gap(ticker: str = "SPX", db=Depends(get_db)):
    """
    Get today's gap for a given ticker (filled or unfilled).
    """
    ticker = normalize_ticker(ticker)

    query = """
        SELECT
            id,
            ticker,
            distance,
            direction,
            fill_price,
            created_at,
            filled_at
        FROM gaps
        WHERE ticker = $1
          AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') =
              DATE(NOW() AT TIME ZONE 'America/Los_Angeles')
        ORDER BY created_at DESC
        LIMIT 1
    """
    gap = await db.fetchrow(query, ticker)

    if not gap:
        return None

    return dict(gap)


@router.get("/history")
async def get_gap_history(
    ticker: str = "SPX",
    start_date: str = None,
    end_date: str = None,
    limit: int = 30,
    db=Depends(get_db)
):
    """
    Get gap history for a given ticker.
    Optionally filter by date range in PT timezone.
    """
    ticker = normalize_ticker(ticker)

    # Build WHERE clause
    where_conditions = ["ticker = $1"]
    params = [ticker]
    param_idx = 2

    if start_date:
        where_conditions.append(f"DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}")
        params.append(datetime.strptime(start_date, "%Y-%m-%d").date())
        param_idx += 1

    if end_date:
        where_conditions.append(f"DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}")
        params.append(datetime.strptime(end_date, "%Y-%m-%d").date())
        param_idx += 1

    where_clause = " AND ".join(where_conditions)

    query = f"""
        SELECT
            id,
            ticker,
            distance,
            direction,
            fill_price,
            created_at,
            filled_at
        FROM gaps
        WHERE {where_clause}
        ORDER BY created_at DESC
        LIMIT {limit}
    """
    gaps = await db.fetch(query, *params)
    return [dict(g) for g in gaps]
