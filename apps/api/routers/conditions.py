"""
Conditions Router

Handles market conditions queries and criteria.
"""

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from schemas.responses import ConditionsCriteriaResponse, ConditionsResponse
from services.profile_config import get_profile_config_service
from utils.dependencies import get_repositories
from utils.ticker import normalize_ticker

router = APIRouter(prefix="/conditions", tags=["Conditions"])


@router.get("/current", response_model=ConditionsResponse, summary="Market Conditions")
async def get_conditions(
    ticker: str = Query(..., description="Ticker symbol (e.g., SPX, MES1, SPY)"),
    limit: int = Query(default=100, ge=1, le=1000, description="Maximum conditions to return"),
    repos: Repositories = Depends(get_repositories),
) -> ConditionsResponse:
    """Market conditions for a given ticker."""
    ticker = normalize_ticker(ticker)
    conditions = await repos.conditions.get_conditions(ticker, limit)
    items = [dict(c) for c in conditions]
    return {"items": items, "count": len(items), "limit": limit}


@router.get("/criteria", response_model=ConditionsCriteriaResponse, summary="Conditions Criteria")
async def get_conditions_criteria() -> ConditionsCriteriaResponse:
    """Trading criteria thresholds from active profile configuration."""
    profile_service = get_profile_config_service()
    if profile_service:
        config = await profile_service.get_config()
        qual_config = config.get("trade_alert_qualification", {})
    else:
        qual_config = {}
    conditions_config = qual_config.get("conditions", {})

    return {
        "volatility": {
            "min_percentile": conditions_config.get("min_volatility_percentile", 25),
            "excellent_threshold": 60,
        },
        "overextension": {
            "high_threshold": 1.5,
            "extreme_threshold": 2.0,
        },
        "opinion_score": {
            "prime_threshold": 8.0,
            "developing_threshold": 6.0,
            "weak_threshold": 4.0,
        },
        "price_deviation": {"significant_threshold": 1.5},
    }
