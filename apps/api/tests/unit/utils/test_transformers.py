"""
Unit tests for transformer utilities.

Tests the functions in utils/transformers.py that convert database records
to API response format.
"""

from datetime import datetime
from decimal import Decimal

import pytest
import pytz

from utils.transformers import (
    safe_float,
    safe_int,
    safe_round,
    transform_pending_trade,
)


class TestSafeFloat:
    """Tests for safe_float function."""

    def test_converts_decimal_to_float(self):
        """Should convert Decimal to float."""
        result = safe_float(Decimal("6940.00"))
        assert result == 6940.0
        assert isinstance(result, float)

    def test_converts_string_to_float(self):
        """Should convert numeric string to float."""
        result = safe_float("6940.50")
        assert result == 6940.5
        assert isinstance(result, float)

    def test_converts_int_to_float(self):
        """Should convert int to float."""
        result = safe_float(100)
        assert result == 100.0
        assert isinstance(result, float)

    def test_returns_float_unchanged(self):
        """Should return float as-is."""
        result = safe_float(6940.0)
        assert result == 6940.0

    def test_returns_none_for_none(self):
        """Should return None for None input."""
        result = safe_float(None)
        assert result is None

    def test_returns_none_for_invalid_string(self):
        """Should return None for non-numeric string."""
        result = safe_float("not a number")
        assert result is None

    def test_returns_none_for_empty_string(self):
        """Should return None for empty string."""
        result = safe_float("")
        assert result is None


class TestSafeInt:
    """Tests for safe_int function."""

    def test_converts_decimal_to_int(self):
        """Should convert Decimal to int."""
        result = safe_int(Decimal("75"))
        assert result == 75
        assert isinstance(result, int)

    def test_converts_string_to_int(self):
        """Should convert numeric string to int."""
        result = safe_int("80")
        assert result == 80
        assert isinstance(result, int)

    def test_converts_float_to_int(self):
        """Should convert float to int (truncating)."""
        result = safe_int(75.9)
        assert result == 75
        assert isinstance(result, int)

    def test_returns_int_unchanged(self):
        """Should return int as-is."""
        result = safe_int(100)
        assert result == 100

    def test_returns_none_for_none(self):
        """Should return None for None input."""
        result = safe_int(None)
        assert result is None

    def test_returns_none_for_invalid_string(self):
        """Should return None for non-numeric string."""
        result = safe_int("not a number")
        assert result is None


class TestSafeRound:
    """Tests for safe_round function."""

    def test_rounds_to_specified_decimals(self):
        """Should round to specified decimal places."""
        result = safe_round(6940.567, 2)
        assert result == 6940.57

    def test_rounds_decimal_to_int(self):
        """Should round Decimal to nearest int when decimals=0."""
        result = safe_round(Decimal("6940.6"), 0)
        assert result == 6941.0

    def test_returns_none_for_none(self):
        """Should return None for None input."""
        result = safe_round(None, 2)
        assert result is None


class TestTransformPendingTrade:
    """Tests for transform_pending_trade function."""

    @pytest.fixture
    def sample_pending_trade(self):
        """Sample pending trade record from database."""
        return {
            "id": "f5f853ea-86d3-400a-baec-92c4ad22759a",
            "opened_at": datetime(2026, 1, 8, 18, 40, 51, tzinfo=pytz.UTC),
            "ticker": "SPX",
            "direction": "bearish",
            "option_type": "put",
            "trading_account": "Brokerage",
            "status": "pending",
            "limit_price": Decimal("6940.00"),
            "entry_price": Decimal("6940.00"),
            "entry_price_mode": "limit_spx",
            "target_mode": "spx_price",
            "spx_profit_target": Decimal("6905.00"),
            "spx_stop_loss": Decimal("6950.00"),
            "breakeven_mode": "option_pct",
            "spx_breakeven_price": None,
            "raw_score": 75,
            "qualified_score": 80,
            "qualification_details": {"boost": 5},
        }

    def test_converts_decimal_limit_price_to_float(self, sample_pending_trade):
        """Should convert Decimal limit_price to float."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["limit_price"] == 6940.0
        assert isinstance(result["limit_price"], float)

    def test_converts_decimal_entry_price_to_float(self, sample_pending_trade):
        """Should convert Decimal entry_price to float."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["entry_price"] == 6940.0
        assert isinstance(result["entry_price"], float)

    def test_converts_decimal_spx_targets_to_float(self, sample_pending_trade):
        """Should convert Decimal SPX target/stop to float."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["spx_profit_target"] == 6905.0
        assert isinstance(result["spx_profit_target"], float)
        assert result["spx_stop_loss"] == 6950.0
        assert isinstance(result["spx_stop_loss"], float)

    def test_handles_null_spx_breakeven_price(self, sample_pending_trade):
        """Should handle None spx_breakeven_price."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["spx_breakeven_price"] is None

    def test_converts_uuid_to_string(self, sample_pending_trade):
        """Should convert id to string."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["id"] == "f5f853ea-86d3-400a-baec-92c4ad22759a"
        assert isinstance(result["id"], str)

    def test_converts_datetime_to_iso_string(self, sample_pending_trade):
        """Should convert opened_at to ISO format string."""
        result = transform_pending_trade(sample_pending_trade)

        assert "2026-01-08" in result["opened_at"]
        assert isinstance(result["opened_at"], str)

    def test_includes_all_expected_fields(self, sample_pending_trade):
        """Should include all expected fields in output."""
        result = transform_pending_trade(sample_pending_trade)

        expected_fields = [
            "id",
            "opened_at",
            "ticker",
            "direction",
            "option_type",
            "trading_account",
            "status",
            "limit_price",
            "entry_price",
            "entry_price_mode",
            "target_mode",
            "spx_profit_target",
            "spx_stop_loss",
            "breakeven_mode",
            "spx_breakeven_price",
            "raw_score",
            "qualified_score",
            "qualification_details",
        ]
        for field in expected_fields:
            assert field in result, f"Missing field: {field}"

    def test_handles_missing_optional_fields(self):
        """Should handle missing optional fields gracefully."""
        minimal_trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "SPX",
            "trading_account": "Test",
            "status": "pending",
        }

        result = transform_pending_trade(minimal_trade)

        assert result["id"] == "test-id"
        assert result["limit_price"] is None
        assert result["spx_profit_target"] is None

    def test_derives_direction_from_option_type(self):
        """Should derive direction from option_type if not present."""
        trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "SPX",
            "trading_account": "Test",
            "status": "pending",
            "option_type": "call",
            # No direction field
        }

        result = transform_pending_trade(trade)

        assert result["direction"] == "bullish"
