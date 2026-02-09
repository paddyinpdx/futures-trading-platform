"""
Error Handling Utilities - Context managers and decorators for centralized error handling.

Provides two patterns for error handling:

1. critical_section - Context manager for code paths that must not fail silently
   Use for: Trade monitoring, exit condition checking, trade execution

2. handle_errors - Decorator for non-critical operations where we log but continue
   Use for: TTS, WebSocket broadcasts, background tasks

Usage:
    # Context manager for critical paths
    async with critical_section(
        error_service,
        context="ema_exit_check",
        error_code="EMA_CHECK_FAILED",
        details={"trade_id": str(trade_id)},
    ):
        ema_level = await self._get_ema_level(...)

    # Decorator for non-critical paths
    @handle_errors("tts_announcement", severity=ErrorSeverity.WARNING, swallow=True)
    async def announce_trade(self, trade):
        # TTS code - failure is acceptable
"""

from __future__ import annotations

import traceback
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import wraps
from typing import TYPE_CHECKING, Any, Callable, Optional

from utils.logger import log_error

if TYPE_CHECKING:
    from services.error_service import ErrorService, ErrorSeverity

# Backtest fast path: skip error reporting overhead in critical_section
_backtest_fast_path: bool = False


def set_backtest_fast_path(enabled: bool) -> None:
    """Enable/disable backtest fast path for critical_section."""
    global _backtest_fast_path
    _backtest_fast_path = enabled


@asynccontextmanager
async def critical_section(
    error_service: Optional["ErrorService"],
    context: str,
    error_code: str,
    details: Optional[dict[str, Any]] = None,
    notify_on_error: bool = True,
) -> AsyncGenerator[None, None]:
    """
    Context manager for critical code paths that must not fail silently.

    When an exception occurs:
    1. Reports the error via ErrorService (logs, persists, notifies)
    2. Re-raises the exception so the caller knows it failed

    In backtest mode (fast path), skips error reporting and just yields.
    Exceptions propagate naturally without interception.

    Args:
        error_service: ErrorService instance for reporting (if None, falls back to logging)
        context: Error context (e.g., "ema_exit_check", "trade_execution")
        error_code: Error code for categorization (e.g., "EMA_CHECK_FAILED")
        details: Additional context (trade_id, ticker, etc.)
        notify_on_error: Whether to broadcast to frontend (default True)

    Example:
        async with critical_section(
            error_service,
            "ema_exit_check",
            "EMA_CHECK_FAILED",
            {"trade_id": str(trade_id), "ticker": "SPX"}
        ):
            # If this fails, error is reported and re-raised
            ema_level = await self._get_ema_level(ticker, timeframe, period)
    """
    if _backtest_fast_path:
        yield
        return

    from services.error_service import ErrorSeverity

    try:
        yield
    except Exception as e:
        if error_service:
            await error_service.report_error(
                exception=e,
                context=context,
                severity=ErrorSeverity.CRITICAL,
                notify_user=notify_on_error,
                error_code=error_code,
                details=details,
            )
        else:
            # Fallback: log with traceback when no error_service available
            tb = traceback.format_exc()
            log_error(f"[{error_code}] {context}: {e}\n{tb}")
        raise  # Re-raise so caller knows it failed


def handle_errors(
    context: str,
    severity: Optional["ErrorSeverity"] = None,
    notify_user: bool = False,
    swallow: bool = True,
    error_code: Optional[str] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    Decorator for non-critical paths where we want to log but continue.

    When an exception occurs:
    1. Reports the error via ErrorService (logs, persists, optionally notifies)
    2. If swallow=True, returns None and continues
    3. If swallow=False, re-raises the exception

    Use this for operations where failure is acceptable and shouldn't crash
    the system (TTS, broadcasts, non-critical background tasks).

    Args:
        context: Error context (e.g., "tts_announcement", "websocket_broadcast")
        severity: Error severity (default WARNING for swallowed errors)
        notify_user: Whether to broadcast to frontend (default False)
        swallow: If True, catch and continue; if False, re-raise (default True)
        error_code: Optional error code for categorization

    Requirements:
        The decorated method must be on an object that has an 'error_service' attribute,
        OR the first argument must be an object with 'error_service'.
        If neither is available, falls back to simple logging.

    Example:
        @handle_errors("tts_announcement", swallow=True)
        async def announce_trade(self, trade):
            # If this fails, error is logged but execution continues
            await kokoro_tts.speak(message)
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await func(*args, **kwargs)
            except Exception as e:
                # Try to get error_service from first arg (self)
                error_service = None
                if args:
                    error_service = getattr(args[0], "error_service", None)

                if error_service:
                    from services.error_service import ErrorSeverity

                    # Use provided severity or default to WARNING for swallowed errors
                    actual_severity = severity if severity else ErrorSeverity.WARNING
                    await error_service.report_error(
                        exception=e,
                        context=context,
                        severity=actual_severity,
                        notify_user=notify_user,
                        error_code=error_code,
                    )
                else:
                    # Fallback: simple logging if no error_service available
                    tb = traceback.format_exc()
                    log_error(f"{context}: {e}\n{tb}")

                if not swallow:
                    raise
                return None

        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return func(*args, **kwargs)
            except Exception as e:
                # Sync functions just log - no async error_service call
                tb = traceback.format_exc()
                log_error(f"{context}: {e}\n{tb}")

                if not swallow:
                    raise
                return None

        # Return appropriate wrapper based on whether function is async
        import asyncio

        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        return sync_wrapper

    return decorator
