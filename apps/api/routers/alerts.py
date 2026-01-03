"""
Alerts Router

Handles alert queries, indicator versions, and skipped signals.
"""

from datetime import datetime
from fastapi import APIRouter, Depends

from utils.dependencies import get_db

router = APIRouter(prefix="/alerts", tags=["Alerts"])


@router.get("")
async def get_alerts(
    limit: int = 100,
    offset: int = 0,
    alert_type: str = "trade",
    start_date: str = None,
    end_date: str = None,
    db=Depends(get_db)
):
    """
    Get recent alerts with optional filtering.

    Args:
        limit: Maximum number of alerts to return (default 100)
        offset: Number of alerts to skip (default 0)
        alert_type: Type of alerts to return - "trade" or "level" (default "trade")
        start_date: Filter alerts from this date (YYYY-MM-DD) in PT timezone
        end_date: Filter alerts to this date (YYYY-MM-DD) in PT timezone
    """
    # Build WHERE clause conditions
    where_conditions = []
    params = []
    param_idx = 1

    if start_date:
        where_conditions.append(f"DATE(a.created_at AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}")
        params.append(datetime.strptime(start_date, "%Y-%m-%d").date())
        param_idx += 1

    if end_date:
        where_conditions.append(f"DATE(a.created_at AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}")
        params.append(datetime.strptime(end_date, "%Y-%m-%d").date())
        param_idx += 1

    where_clause = f"WHERE {' AND '.join(where_conditions)}" if where_conditions else ""

    if alert_type == "level":
        # Query level_alerts (informational proximity alerts)
        query = f"""
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.level_name,
                a.level_price,
                a.current_price,
                a.distance,
                a.proximity_type,
                a.message,
                a.icons
            FROM level_alerts a
            {where_clause}
            ORDER BY a.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """
    else:
        # Query trade_alerts (actionable signals) with confidence details
        query = f"""
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.direction,
                a.confidence as raw_confidence,
                a.price,
                a.message,
                a.icons,
                a.traded,
                c.raw_score,
                c.qualified_score,
                c.qualification_details,
                a.confidence_id
            FROM trade_alerts a
            LEFT JOIN confidences c ON a.confidence_id = c.id
            {where_clause}
            ORDER BY a.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """

    params.extend([limit, offset])

    alerts = await db.fetch(query, *params)

    # Format response, mapping database field names to frontend expectations
    result = []
    for alert in alerts:
        alert_dict = dict(alert)
        # Map 'traded' to 'has_trade' for frontend compatibility
        if 'traded' in alert_dict:
            alert_dict['has_trade'] = alert_dict.pop('traded')
        # Add alert_type field to identify the type of alert
        alert_dict['alert_type'] = alert_type
        result.append(alert_dict)

    return result


@router.get("/indicator-versions")
async def get_indicator_versions(source: str = "reversals", db=Depends(get_db)):
    """
    Get unique indicator versions for a given source.

    Args:
        source: Alert source to filter by (default 'reversals')

    Returns:
        List of objects with version, settings, and count
    """
    query = """
        SELECT
            indicator_version,
            indicator_settings,
            COUNT(*) as count
        FROM alerts
        WHERE source = $1 AND indicator_version IS NOT NULL
        GROUP BY indicator_version, indicator_settings
        ORDER BY indicator_version DESC
    """

    versions = await db.fetch(query, source)
    return [dict(v) for v in versions]


# Signals endpoints - closely related to alerts
signals_router = APIRouter(prefix="/signals", tags=["Signals"])


@signals_router.get("/skipped")
async def get_skipped_signals(limit: int = 100, offset: int = 0, db=Depends(get_db)):
    """
    Get signals that were skipped by signal qualification.

    Returns alerts with confidence records where action = 'skip',
    including the full qualification details showing why they were skipped.

    Args:
        limit: Maximum number of signals to return (default 100)
        offset: Number of signals to skip (default 0)

    Returns:
        List of skipped signals with qualification details
    """
    query = """
        SELECT
            a.id,
            a.timestamp,
            a.ticker,
            a.source,
            a.message,
            a.direction,
            a.price,
            a.alert_type,
            c.raw_score,
            c.qualified_score,
            c.qualification_details,
            c.created_at as qualification_timestamp
        FROM alerts a
        INNER JOIN confidences c ON a.confidence_id = c.id
        WHERE c.qualification_details->>'action' = 'skip'
        ORDER BY a.timestamp DESC
        LIMIT $1 OFFSET $2
    """

    skipped = await db.fetch(query, limit, offset)

    return {
        "skipped_signals": [dict(s) for s in skipped],
        "count": len(skipped)
    }
