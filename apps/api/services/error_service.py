"""
Error Service - Centralized error reporting with logging, persistence, and notifications.

Provides a single point for error handling that:
1. Logs errors with full tracebacks
2. Persists errors to the events table for auditing
3. Publishes ErrorRaisedEvent for UI notifications

Usage:
    from services.error_service import ErrorService, ErrorSeverity

    error_service = ErrorService(db_pool, event_bus)

    try:
        # critical operation
    except Exception as e:
        await error_service.report_error(
            exception=e,
            context="trade_monitoring",
            severity=ErrorSeverity.CRITICAL,
            error_code="EMA_CHECK_FAILED",
            details={"trade_id": str(trade_id), "ticker": "SPX"},
        )
"""

from __future__ import annotations

import traceback
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Optional

from domain.types import JsonValue

import pytz

from events import ErrorRaisedEvent
from repositories.events import EventRepository
from utils.logger import log_error, log_warning

if TYPE_CHECKING:
    import asyncpg
    from events import EventBus


class ErrorSeverity(Enum):
    """
    Error severity levels for categorizing errors.

    CRITICAL: Trade protection failures - MUST notify user immediately
              Examples: EMA check failed, stop loss check failed, broker connection lost
    ERROR:    Operation failed but system continues
              Examples: Database query failed, API call failed
    WARNING:  Degraded functionality, non-critical
              Examples: TTS failed, WebSocket broadcast failed
    """

    CRITICAL = "critical"
    ERROR = "error"
    WARNING = "warning"


class ErrorService:
    """
    Centralized error reporting service.

    Responsibilities:
    - Log errors with full tracebacks for debugging
    - Persist errors to events table for audit/analysis
    - Publish ErrorRaisedEvent for UI notifications
    - Categorize errors by severity

    Usage:
        error_service = ErrorService(db_pool, event_bus)
        await error_service.report_error(
            exception=e,
            context="trade_monitoring",
            severity=ErrorSeverity.CRITICAL,
            error_code="EMA_CHECK_FAILED",
            details={"trade_id": "...", "ticker": "SPX"},
        )
    """

    def __init__(
        self,
        db_pool: "asyncpg.Pool",
        event_bus: "EventBus",
    ):
        """
        Initialize error service.

        Args:
            db_pool: Database connection pool for persisting errors
            event_bus: Event bus for publishing ErrorRaisedEvent
        """
        self.db_pool = db_pool
        self.event_bus = event_bus
        self.event_repo = EventRepository(db_pool)

    async def report_error(
        self,
        exception: Exception,
        context: str,
        severity: ErrorSeverity = ErrorSeverity.ERROR,
        notify_user: bool = True,
        error_code: Optional[str] = None,
        details: Optional[dict[str, JsonValue]] = None,
    ) -> None:
        """
        Report an error: log, persist, and optionally notify.

        Args:
            exception: The exception that was caught
            context: Where the error occurred (e.g., "trade_monitoring", "alert_processing")
            severity: Error severity level (CRITICAL, ERROR, WARNING)
            notify_user: Whether to publish ErrorRaisedEvent for UI notification
            error_code: Optional error code for categorization (e.g., "EMA_CHECK_FAILED")
            details: Optional dict with additional context (trade_id, ticker, etc.)
        """
        # 1. Format message and traceback
        tb = traceback.format_exc()
        # Handle case where there's no active exception (traceback.format_exc returns "NoneType: None\n")
        if "NoneType: None" in tb:
            tb = "".join(
                traceback.format_exception(type(exception), exception, exception.__traceback__)
            )

        message = f"{type(exception).__name__}: {str(exception)}"

        # 2. Log with appropriate level and full traceback
        if severity == ErrorSeverity.CRITICAL:
            log_error(f"[CRITICAL] {context}: {message}\n{tb}")
        elif severity == ErrorSeverity.WARNING:
            log_warning(f"{context}: {message}")
        else:
            log_error(f"{context}: {message}\n{tb}")

        # 3. Persist to events table (deduplicated - same error on same day increments count)
        error_id = await self.event_repo.insert_error(
            {
                "message": message,
                "context": context,
                "severity": severity.value,
                "error_code": error_code,
                "details": details,
                # Only store traceback for non-warning severity
                "traceback": tb if severity != ErrorSeverity.WARNING else None,
            }
        )

        # 4. Publish to event bus (triggers WebSocket broadcast)
        if notify_user:
            await self.event_bus.publish(
                "ErrorRaisedEvent",
                ErrorRaisedEvent(
                    message=message,
                    timestamp=datetime.now(pytz.UTC),
                    context=context,
                    severity=severity.value,
                    error_code=error_code,
                    details=details,
                    # Only include traceback in event for CRITICAL errors
                    traceback=tb if severity == ErrorSeverity.CRITICAL else None,
                    # Include database ID for dismiss functionality
                    id=str(error_id) if error_id else None,
                ),
            )

    async def report_critical(
        self,
        exception: Exception,
        context: str,
        error_code: Optional[str] = None,
        details: Optional[dict[str, JsonValue]] = None,
    ) -> None:
        """
        Convenience method for reporting critical errors.

        Critical errors ALWAYS notify the user.
        """
        await self.report_error(
            exception=exception,
            context=context,
            severity=ErrorSeverity.CRITICAL,
            notify_user=True,
            error_code=error_code,
            details=details,
        )

    async def report_warning(
        self,
        exception: Exception,
        context: str,
        notify_user: bool = False,
        error_code: Optional[str] = None,
        details: Optional[dict[str, JsonValue]] = None,
    ) -> None:
        """
        Convenience method for reporting warnings.

        Warnings do NOT notify user by default (degraded functionality is OK).
        """
        await self.report_error(
            exception=exception,
            context=context,
            severity=ErrorSeverity.WARNING,
            notify_user=notify_user,
            error_code=error_code,
            details=details,
        )
