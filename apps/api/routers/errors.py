"""
Errors Router - API endpoints for querying error history.

Provides access to persisted errors for debugging and monitoring.
"""

from typing import Optional, TypedDict
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from schemas.responses import ErrorsListResponse
from utils.dependencies import get_repositories


class DismissErrorResponse(TypedDict):
    """Response from dismissing a single error."""

    dismissed: bool
    error_id: str


class DismissAllErrorsResponse(TypedDict):
    """Response from dismissing all errors."""

    dismissed_count: int


router = APIRouter(prefix="/errors", tags=["Errors"])


@router.get("", summary="List Errors", response_model=ErrorsListResponse)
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
):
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


@router.delete("/{error_id}", summary="Dismiss Error")
async def dismiss_error(
    error_id: UUID,
    repos: Repositories = Depends(get_repositories),
) -> DismissErrorResponse:
    """
    Dismiss (soft delete) a specific error.

    The error won't appear in future queries but remains in the database.
    """
    dismissed = await repos.events.dismiss_error(error_id)
    return {"dismissed": dismissed, "error_id": str(error_id)}


@router.delete("", summary="Dismiss All Errors")
async def dismiss_all_errors(
    repos: Repositories = Depends(get_repositories),
) -> DismissAllErrorsResponse:
    """
    Dismiss (soft delete) all errors.

    Errors won't appear in future queries but remain in the database.
    """
    count = await repos.events.dismiss_all_errors()
    return {"dismissed_count": count}
