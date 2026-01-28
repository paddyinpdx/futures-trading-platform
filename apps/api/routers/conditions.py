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


@router.get("/current", response_model=ConditionsResponse, summary="List Conditions")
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


@router.get(
    "/thresholds", response_model=ConditionsCriteriaResponse, summary="Condition Thresholds"
)
async def get_conditions_criteria() -> ConditionsCriteriaResponse:
    """
    Threshold values for classifying market conditions.

    Used by the frontend to highlight favorable conditions on charts and display
    contextual tooltips (e.g., "≥60% volatility is excellent for 0DTE").

    Returns thresholds for:
    - **volatility**: ATR percentile thresholds (min_percentile blocks trades, excellent_threshold highlights)
    - **overextension**: EMA distance thresholds indicating rubber-band snapback potential
    - **opinion_score**: Market structure quality thresholds (prime/developing/weak)
    - **price_deviation**: Distance from mean thresholds for mean-reversion setups
    """
    profile_service = get_profile_config_service()
    if profile_service:
        try:
            settings = await profile_service.get_profile_settings()
            conditions_settings = settings.qualification.conditions
        except Exception:  # noqa: BLE001 - graceful fallback to defaults
            # Fall back to defaults if no active profile
            conditions_settings = None
    else:
        conditions_settings = None

    # Use typed access with fallback to defaults
    if conditions_settings:
        min_vol_pct = conditions_settings.min_volatility_percentile
    else:
        min_vol_pct = 25  # Default

    return {
        "volatility": {
            "min_percentile": min_vol_pct,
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
