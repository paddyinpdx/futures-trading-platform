"""
Alerts Router

Handles alert queries, indicator versions, and skipped signals.
"""

from datetime import datetime
from fastapi import APIRouter, Depends

from repositories import Repositories
from utils.dependencies import get_repositories
from utils.exceptions import ValidationError

router = APIRouter(prefix="/alerts", tags=["Alerts"])


def _format_trade_alert(alert: dict) -> dict:
    """Format a trade alert for frontend compatibility."""
    alert_dict = dict(alert)
    # Map 'traded' to 'has_trade' for frontend compatibility
    if 'traded' in alert_dict:
        alert_dict['has_trade'] = alert_dict.pop('traded')
    alert_dict['alert_type'] = 'trade'
    return alert_dict


def _format_level_alert(alert: dict) -> dict:
    """Format a level alert for frontend compatibility."""
    alert_dict = dict(alert)
    alert_dict['alert_type'] = 'level'
    return alert_dict


@router.get("")
async def get_alerts(
    limit: int = 100,
    offset: int = 0,
    alert_type: str = "trade",
    start_date: str = None,
    end_date: str = None,
    repos: Repositories = Depends(get_repositories)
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
    # Parse dates if provided
    parsed_start = None
    parsed_end = None

    if start_date:
        try:
            parsed_start = datetime.strptime(start_date, "%Y-%m-%d").date()
        except ValueError:
            raise ValidationError(
                f"Invalid start_date format: {start_date}. Expected YYYY-MM-DD.",
                code="INVALID_DATE_FORMAT",
                details={"field": "start_date", "value": start_date}
            )

    if end_date:
        try:
            parsed_end = datetime.strptime(end_date, "%Y-%m-%d").date()
        except ValueError:
            raise ValidationError(
                f"Invalid end_date format: {end_date}. Expected YYYY-MM-DD.",
                code="INVALID_DATE_FORMAT",
                details={"field": "end_date", "value": end_date}
            )

    if alert_type == "level":
        alerts = await repos.alerts.get_level_alerts(
            start_date=parsed_start,
            end_date=parsed_end,
            limit=limit,
            offset=offset
        )
        return [_format_level_alert(a) for a in alerts]
    else:
        alerts = await repos.alerts.get_trade_alerts(
            start_date=parsed_start,
            end_date=parsed_end,
            limit=limit,
            offset=offset
        )
        return [_format_trade_alert(a) for a in alerts]


@router.get("/indicator-versions")
async def get_indicator_versions(
    source: str = "REV",
    repos: Repositories = Depends(get_repositories)
):
    """
    Get alert counts by source.

    Args:
        source: Alert source to filter by (default 'REV')

    Returns:
        List with source and count
    """
    return await repos.alerts.get_indicator_versions(source)


# Signals endpoints - closely related to alerts
signals_router = APIRouter(prefix="/signals", tags=["Signals"])


@signals_router.get("/skipped")
async def get_skipped_signals(
    limit: int = 100,
    offset: int = 0,
    repos: Repositories = Depends(get_repositories)
):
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
    skipped = await repos.alerts.get_skipped_signals(limit, offset)
    return {
        "skipped_signals": skipped,
        "count": len(skipped)
    }
