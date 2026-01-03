"""
Unit tests for custom exceptions.

Tests the exception hierarchy and error response formatting.
"""

import pytest

from utils.exceptions import (
    KeryxError,
    ValidationError,
    NotFoundError,
    ConflictError,
    ServiceUnavailableError,
    TradeNotFoundError,
    TradeAlreadyClosedError,
    InvalidTradeOperationError,
    AlertNotFoundError,
    QuoteNotAvailableError,
)


class TestKeryxError:
    """Tests for base KeryxError class."""

    def test_default_values(self):
        """Should have default status code and error type."""
        error = KeryxError("Test error")

        assert error.status_code == 500
        assert error.error_type == "internal_error"
        assert error.message == "Test error"
        assert error.code == "INTERNAL_ERROR"
        assert error.details == {}

    def test_custom_code(self):
        """Should accept custom error code."""
        error = KeryxError("Test error", code="CUSTOM_CODE")

        assert error.code == "CUSTOM_CODE"

    def test_custom_details(self):
        """Should accept custom details."""
        error = KeryxError("Test error", details={"field": "value"})

        assert error.details == {"field": "value"}

    def test_to_dict(self):
        """Should convert to API response format."""
        error = KeryxError("Test error", code="TEST", details={"key": "val"})

        result = error.to_dict()

        assert result["error"] == "internal_error"
        assert result["code"] == "TEST"
        assert result["message"] == "Test error"
        assert result["details"] == {"key": "val"}

    def test_to_dict_without_details(self):
        """Should omit details if empty."""
        error = KeryxError("Test error")

        result = error.to_dict()

        assert "details" not in result


class TestValidationError:
    """Tests for ValidationError class."""

    def test_status_code(self):
        """Should have 400 status code."""
        error = ValidationError("Invalid input")

        assert error.status_code == 400
        assert error.error_type == "validation_error"


class TestNotFoundError:
    """Tests for NotFoundError class."""

    def test_status_code(self):
        """Should have 404 status code."""
        error = NotFoundError("Resource not found")

        assert error.status_code == 404
        assert error.error_type == "not_found"


class TestConflictError:
    """Tests for ConflictError class."""

    def test_status_code(self):
        """Should have 409 status code."""
        error = ConflictError("Resource conflict")

        assert error.status_code == 409
        assert error.error_type == "conflict"


class TestServiceUnavailableError:
    """Tests for ServiceUnavailableError class."""

    def test_status_code(self):
        """Should have 503 status code."""
        error = ServiceUnavailableError("Service down")

        assert error.status_code == 503
        assert error.error_type == "service_unavailable"


class TestTradeNotFoundError:
    """Tests for TradeNotFoundError class."""

    def test_creates_proper_message(self):
        """Should create message with trade ID."""
        error = TradeNotFoundError("abc-123")

        assert error.message == "Trade not found: abc-123"
        assert error.code == "TRADE_NOT_FOUND"
        assert error.details["trade_id"] == "abc-123"

    def test_inherits_status_code(self):
        """Should have 404 status code from NotFoundError."""
        error = TradeNotFoundError("abc-123")

        assert error.status_code == 404


class TestTradeAlreadyClosedError:
    """Tests for TradeAlreadyClosedError class."""

    def test_creates_proper_message(self):
        """Should create message with trade ID."""
        error = TradeAlreadyClosedError("abc-123")

        assert error.message == "Trade already closed: abc-123"
        assert error.code == "TRADE_ALREADY_CLOSED"

    def test_inherits_status_code(self):
        """Should have 409 status code from ConflictError."""
        error = TradeAlreadyClosedError("abc-123")

        assert error.status_code == 409


class TestInvalidTradeOperationError:
    """Tests for InvalidTradeOperationError class."""

    def test_creates_with_message(self):
        """Should create with custom message."""
        error = InvalidTradeOperationError("Cannot update closed trade")

        assert error.message == "Cannot update closed trade"
        assert error.code == "INVALID_TRADE_OPERATION"

    def test_includes_operation_in_details(self):
        """Should include operation in details when provided."""
        error = InvalidTradeOperationError(
            "Cannot update closed trade",
            operation="update_stop_loss"
        )

        assert error.details["operation"] == "update_stop_loss"

    def test_inherits_status_code(self):
        """Should have 400 status code from ValidationError."""
        error = InvalidTradeOperationError("Invalid")

        assert error.status_code == 400


class TestAlertNotFoundError:
    """Tests for AlertNotFoundError class."""

    def test_creates_proper_message(self):
        """Should create message with alert ID."""
        error = AlertNotFoundError("alert-456")

        assert error.message == "Alert not found: alert-456"
        assert error.code == "ALERT_NOT_FOUND"
        assert error.details["alert_id"] == "alert-456"


class TestQuoteNotAvailableError:
    """Tests for QuoteNotAvailableError class."""

    def test_creates_with_symbol(self):
        """Should create message with symbol."""
        error = QuoteNotAvailableError(symbol="SPXW250103C06000000")

        assert "SPXW250103C06000000" in error.message
        assert error.details["symbol"] == "SPXW250103C06000000"

    def test_creates_with_reason(self):
        """Should include reason in details."""
        error = QuoteNotAvailableError(reason="Market closed")

        assert error.details["reason"] == "Market closed"

    def test_inherits_status_code(self):
        """Should have 503 status code from ServiceUnavailableError."""
        error = QuoteNotAvailableError()

        assert error.status_code == 503
