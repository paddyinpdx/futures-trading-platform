"""
Custom Exception Classes

Provides a hierarchy of exceptions for consistent error handling across the API.
Each exception type maps to a specific HTTP status code and error category.
"""

from typing import Any, Dict, Optional


class KeryxError(Exception):
    """
    Base exception for all Keryx errors.

    Attributes:
        message: Human-readable error message
        code: Machine-readable error code (e.g., "TRADE_NOT_FOUND")
        details: Additional context about the error
        status_code: HTTP status code to return
    """

    status_code: int = 500
    error_type: str = "internal_error"

    def __init__(
        self, message: str, code: Optional[str] = None, details: Optional[Dict[str, Any]] = None
    ):
        self.message = message
        self.code = code or self.error_type.upper()
        self.details = details or {}
        super().__init__(message)

    def to_dict(self) -> Dict[str, Any]:
        """Convert exception to API response format."""
        result: Dict[str, Any] = {
            "error": self.error_type,
            "code": self.code,
            "message": self.message,
        }
        if self.details:
            result["details"] = self.details
        return result


# =============================================================================
# Client Errors (4xx)
# =============================================================================


class ValidationError(KeryxError):
    """
    Invalid input data.

    Used when request parameters fail validation.
    Maps to HTTP 400 Bad Request.
    """

    status_code = 400
    error_type = "validation_error"


class NotFoundError(KeryxError):
    """
    Resource not found.

    Used when a requested resource doesn't exist.
    Maps to HTTP 404 Not Found.
    """

    status_code = 404
    error_type = "not_found"


class ConflictError(KeryxError):
    """
    Resource conflict.

    Used when an operation conflicts with current state.
    Maps to HTTP 409 Conflict.
    """

    status_code = 409
    error_type = "conflict"


class RateLimitError(KeryxError):
    """
    Rate limit exceeded.

    Used when too many requests are made.
    Maps to HTTP 429 Too Many Requests.
    """

    status_code = 429
    error_type = "rate_limit"


# =============================================================================
# Server Errors (5xx)
# =============================================================================


class ServiceUnavailableError(KeryxError):
    """
    Service temporarily unavailable.

    Used when a required service (database, broker API, etc.) is down.
    Maps to HTTP 503 Service Unavailable.
    """

    status_code = 503
    error_type = "service_unavailable"


class ExternalServiceError(KeryxError):
    """
    External service error.

    Used when an external service (IBKR, TradingView) returns an error.
    Maps to HTTP 502 Bad Gateway.
    """

    status_code = 502
    error_type = "external_service_error"


# =============================================================================
# Domain-Specific Errors
# =============================================================================


class TradeError(KeryxError):
    """Base class for trade-related errors."""

    error_type = "trade_error"


class TradeNotFoundError(TradeError, NotFoundError):
    """Trade not found."""

    def __init__(self, trade_id: str, **kwargs: Any) -> None:
        super().__init__(
            message=f"Trade not found: {trade_id}",
            code="TRADE_NOT_FOUND",
            details={"trade_id": str(trade_id)},
            **kwargs,
        )


class TradeAlreadyClosedError(TradeError, ConflictError):
    """Trade already closed."""

    def __init__(self, trade_id: str, **kwargs: Any) -> None:
        super().__init__(
            message=f"Trade already closed: {trade_id}",
            code="TRADE_ALREADY_CLOSED",
            details={"trade_id": str(trade_id)},
            **kwargs,
        )


class InvalidTradeOperationError(TradeError, ValidationError):
    """Invalid trade operation."""

    def __init__(self, message: str, operation: Optional[str] = None, **kwargs: Any) -> None:
        details: Dict[str, Any] = {"operation": operation} if operation else {}
        super().__init__(message=message, code="INVALID_TRADE_OPERATION", details=details, **kwargs)


class AlertError(KeryxError):
    """Base class for alert-related errors."""

    error_type = "alert_error"


class AlertNotFoundError(AlertError, NotFoundError):
    """Alert not found."""

    def __init__(self, alert_id: str, **kwargs: Any) -> None:
        super().__init__(
            message=f"Alert not found: {alert_id}",
            code="ALERT_NOT_FOUND",
            details={"alert_id": str(alert_id)},
            **kwargs,
        )


class QuoteError(KeryxError):
    """Base class for quote-related errors."""

    error_type = "quote_error"


class QuoteNotAvailableError(QuoteError, ServiceUnavailableError):
    """Quote not available."""

    def __init__(
        self,
        symbol: Optional[str] = None,
        reason: Optional[str] = None,
        requires_reauth: bool = False,
        **kwargs: Any,
    ) -> None:
        details: Dict[str, Any] = {}
        if symbol:
            details["symbol"] = symbol
        if reason:
            details["reason"] = reason
        if requires_reauth:
            details["requires_reauth"] = True
        super().__init__(
            message=f"Quote not available{': ' + symbol if symbol else ''}",
            code="QUOTE_NOT_AVAILABLE",
            details=details,
            **kwargs,
        )


class SimulationError(KeryxError):
    """Base class for simulation/replay errors."""

    error_type = "simulation_error"


class NoActiveSessionError(SimulationError, ConflictError):
    """No active simulation session."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            message="No replay session active",
            code="NO_ACTIVE_SESSION",
            **kwargs,
        )


class SessionAlreadyActiveError(SimulationError, ConflictError):
    """Simulation session already active."""

    def __init__(self, session_id: Optional[str] = None, **kwargs: Any) -> None:
        details: Dict[str, Any] = {"session_id": session_id} if session_id else {}
        super().__init__(
            message="A replay session is already active",
            code="SESSION_ALREADY_ACTIVE",
            details=details,
            **kwargs,
        )


class PartialCloseRaceLostError(TradeError, ConflictError):
    """
    Partial close skipped because the trade was already drained by another caller.

    Raised by ``TradeService.partial_close_trade`` when the atomic
    decrement on ``trades.remaining_quantity`` returns no row — either
    because the trade is no longer 'open' or because a concurrent caller
    already consumed at least ``slice_qty`` of the remaining position.
    """

    def __init__(self, trade_id: Any, slice_qty: int, **kwargs: Any) -> None:
        super().__init__(
            message=(
                f"Partial close lost race for trade {trade_id}: trade is no "
                f"longer open or another caller already drained {slice_qty} contracts"
            ),
            code="PARTIAL_CLOSE_RACE_LOST",
            details={"trade_id": str(trade_id), "slice_qty": slice_qty},
            **kwargs,
        )


class PartialCloseMisalignedError(TradeError, ConflictError):
    """
    Keryx-initiated partial close rejected — the requested quantity can't be
    met by flattening whole brackets.

    Each surviving bracket protects its own contract(s). An operator partial
    close sheds protection in whole-bracket units; if the requested quantity
    falls *inside* a bracket (e.g. one bracket of 2 and the operator asks to
    close 1), cancelling that bracket would over-shed protection on a contract
    still held at IBKR. Reject rather than leave a naked fragment. Today's
    layout is N parallel 1-contract brackets, so any 1..N-1 request aligns.
    """

    def __init__(self, trade_id: Any, requested: int, **kwargs: Any) -> None:
        super().__init__(
            message=(
                f"Partial close of {requested} for trade {trade_id} does not align "
                f"to bracket boundaries — flatten whole brackets at IBKR or use full close"
            ),
            code="PARTIAL_CLOSE_MISALIGNED",
            details={"trade_id": str(trade_id), "requested": requested},
            **kwargs,
        )


class CircuitBreakerBlockedError(TradeError):
    """Trade blocked by circuit breaker re-check after direction_change closures."""

    def __init__(self, combined_pnl: float, daily_loss_limit: float, **kwargs: Any) -> None:
        super().__init__(
            message=(
                f"Circuit breaker blocked after direction_change: "
                f"${abs(combined_pnl):.0f} combined loss exceeds ${daily_loss_limit:.0f} limit"
            ),
            code="CIRCUIT_BREAKER_BLOCKED",
            details={
                "combined_pnl": combined_pnl,
                "daily_loss_limit": daily_loss_limit,
            },
            **kwargs,
        )


class DirectionChangeBlockedError(TradeError):
    """New trade skipped: an opposing open trade outranks the opener.

    Raised when a trade-opening alert faces an opposing-direction open trade
    whose source it is not permitted to close (per the per-source close-row).
    The opener yields to the higher-precedence position. The skip is recorded
    as `yielded_to_<blocking_source>` for backtest analysis.
    """

    def __init__(self, blocking_source: str, **kwargs: Any) -> None:
        super().__init__(
            message=(
                f"Trade skipped: opposing open {blocking_source} trade outranks this "
                f"opener and may not be closed"
            ),
            code=f"YIELDED_TO_{blocking_source.upper()}",
            details={"blocking_source": blocking_source},
            **kwargs,
        )

    @property
    def skip_reason(self) -> str:
        """BT-queryable skip reason label, e.g. `yielded_to_lrctag`."""
        return self.code.lower()


class ConfigurationError(KeryxError):
    """
    Configuration error.

    Used when configuration is missing or invalid.
    """

    status_code = 500
    error_type = "configuration_error"


class DatabaseError(KeryxError):
    """
    Database error.

    Used when database operations fail.
    """

    status_code = 503
    error_type = "database_error"
