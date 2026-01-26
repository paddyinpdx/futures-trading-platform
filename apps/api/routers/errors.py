"""
Errors Router - API endpoints for querying error history.

Provides access to persisted errors for debugging and monitoring.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from utils.dependencies import get_repositories

router = APIRouter(prefix="/errors", tags=["Errors"])


@router.get("")
async def get_errors(
    limit: int = Query(default=50, ge=1, le=500, description="Maximum number of errors to return"),
    severity: Optional[str] = Query(
        default=None,
        description="Filter by severity: 'critical', 'error', or 'warning'",
    ),
    context: Optional[str] = Query(
        default=None,
        description="Filter by context (e.g., 'trade_monitoring', 'alert_processing')",
    ),
    grouped: bool = Query(
        default=True,
        description="Group identical errors and return count (default True)",
    ),
    repos: Repositories = Depends(get_repositories),
) -> dict:
    """
    Get recent errors from the system.

    Returns errors persisted by ErrorService, with optional filtering by:
    - severity: critical, error, warning
    - context: trade_monitoring, alert_processing, etc.

    By default, identical errors are grouped with a count field.
    Errors are ordered by timestamp descending (most recent first).
    """
    errors = await repos.events.get_errors(
        limit=limit,
        severity=severity,
        context=context,
        grouped=grouped,
    )

    # Calculate total count (sum of all counts if grouped)
    total_count = sum(e.get("count", 1) for e in errors) if grouped else len(errors)

    return {
        "errors": errors,
        "count": len(errors),
        "total_count": total_count,
        "grouped": grouped,
        "filters": {
            "severity": severity,
            "context": context,
            "limit": limit,
        },
    }
