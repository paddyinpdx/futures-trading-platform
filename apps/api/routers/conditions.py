"""
Conditions Router

Handles market conditions queries and criteria.
"""

from fastapi import APIRouter, Depends, Query, Request

from repositories import Repositories
from utils.dependencies import get_repositories
from utils.ticker import normalize_ticker

router = APIRouter(prefix="/conditions", tags=["Conditions"])


@router.get("/current")
async def get_conditions(
    ticker: str = Query(default="SPX", description="Ticker symbol"),
    limit: int = Query(default=100, ge=1, le=1000, description="Maximum conditions to return"),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get market conditions for a given ticker.
    Returns most recent conditions, ordered by timestamp descending.
    """
    ticker = normalize_ticker(ticker)
    conditions = await repos.conditions.get_conditions(ticker, limit)
    items = [dict(c) for c in conditions]
    return {"items": items, "count": len(items), "limit": limit}


@router.get("/criteria")
async def get_conditions_criteria(request: Request):
    """
    Get the "good for trading" criteria from trade_alert_qualification config.
    Single source of truth for condition thresholds used in qualification logic.
    """
    config = request.app.state.config
    qual_config = config.get("trade_alert_qualification", {})
    conditions_config = qual_config.get("conditions", {})

    return {
        "volatility": {
            "min_percentile": conditions_config.get("min_volatility_percentile", 25),
            "excellent_threshold": 60,  # Hardcoded in comments/docs as "excellent"
        },
        "overextension": {
            "high_threshold": 1.5,  # From overextension_boost.high
            "extreme_threshold": 2.0,  # From overextension_boost.extreme
        },
        "opinion_score": {
            "prime_threshold": 8.0,  # From opinion_boost.prime
            "developing_threshold": 6.0,  # From opinion_boost.developing
            "weak_threshold": 4.0,  # From opinion_boost.weak
        },
        "price_deviation": {
            "significant_threshold": 1.5  # Referenced in tooltips as "significant"
        },
    }
