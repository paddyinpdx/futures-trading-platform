"""
Levels Router

Handles key levels queries (static and dynamic price levels).
"""

from fastapi import APIRouter, Depends

from utils.dependencies import get_db

router = APIRouter(prefix="/levels", tags=["Levels"])


def normalize_ticker(ticker: str) -> str:
    """Strip '!' from ticker for consistent storage."""
    return ticker.replace("!", "")


@router.get("/current")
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
            created_at
        FROM levels
        WHERE ticker = $1
        ORDER BY name, created_at DESC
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
