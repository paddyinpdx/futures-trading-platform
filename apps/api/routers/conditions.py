"""
Conditions Router

Handles market conditions queries and criteria.
"""

from fastapi import APIRouter, Depends, Request

from utils.dependencies import get_db

router = APIRouter(prefix="/conditions", tags=["Conditions"])


def normalize_ticker(ticker: str) -> str:
    """Strip '!' from ticker for consistent storage."""
    return ticker.replace("!", "")


@router.get("/current")
async def get_conditions(ticker: str = "SPX", limit: int = 100, db=Depends(get_db)):
    """
    Get market conditions for a given ticker.
    Returns most recent conditions, ordered by timestamp descending.
    """
    ticker = normalize_ticker(ticker)

    query = """
        SELECT
            id,
            ticker,
            created_at,
            opinion_score,
            overextension,
            momentum_state,
            volatility_percentile,
            price_deviation,
            volume_surge,
            price_structure,
            time_multiplier,
            session_progress,
            source,
            version
        FROM market_conditions
        WHERE ticker = $1
        ORDER BY created_at DESC
        LIMIT $2
    """
    conditions = await db.fetch(query, ticker, limit)
    return [dict(c) for c in conditions]


@router.get("/criteria")
async def get_conditions_criteria(request: Request):
    """
    Get the "good for trading" criteria from signal_qualification config.
    Single source of truth for condition thresholds used in qualification logic.
    """
    config = request.app.state.config
    qual_config = config.get("signal_qualification", {})
    conditions_config = qual_config.get("conditions", {})

    return {
        "volatility": {
            "min_percentile": conditions_config.get("min_volatility_percentile", 25),
            "excellent_threshold": 60  # Hardcoded in comments/docs as "excellent"
        },
        "overextension": {
            "high_threshold": 1.5,    # From overextension_boost.high
            "extreme_threshold": 2.0   # From overextension_boost.extreme
        },
        "opinion_score": {
            "prime_threshold": 8.0,       # From opinion_boost.prime
            "developing_threshold": 6.0,  # From opinion_boost.developing
            "weak_threshold": 4.0         # From opinion_boost.weak
        },
        "price_deviation": {
            "significant_threshold": 1.5  # Referenced in tooltips as "significant"
        }
    }
