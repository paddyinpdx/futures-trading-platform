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
    transform_target_fields,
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
            "ticker": "MES1",
            "direction": "short",  # New schema uses long/short
            "trading_account": "Brokerage",
            "status": "pending",
            "limit_price": Decimal("6940.00"),
            "entry_price": Decimal("6940.00"),
            "price_profit_target": Decimal("6905.00"),
            "price_stop_loss": Decimal("6950.00"),
            "breakeven_mode": "price_pct",
            "price_breakeven": None,
            "raw_score": 75,
            "qualified_score": 80,
            "qualification_details": {"boost": 5},
        }

    def test_converts_decimal_limit_price_to_float(self, sample_pending_trade):
        """Should convert Decimal limit_price to float."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["limit_price"] == 6940.0
        assert isinstance(result["limit_price"], float)

    def test_converts_quantity(self, sample_pending_trade):
        """Should include quantity in output."""
        sample_pending_trade["quantity"] = 2
        result = transform_pending_trade(sample_pending_trade)

        assert result["quantity"] == 2

    def test_converts_decimal_price_targets_to_float(self, sample_pending_trade):
        """Should convert Decimal price target/stop to float."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["price_profit_target"] == 6905.0
        assert isinstance(result["price_profit_target"], float)
        assert result["price_stop_loss"] == 6950.0
        assert isinstance(result["price_stop_loss"], float)

    def test_handles_null_stop_loss(self, sample_pending_trade):
        """Should handle None price_stop_loss."""
        sample_pending_trade["price_stop_loss"] = None
        result = transform_pending_trade(sample_pending_trade)

        assert result["price_stop_loss"] is None

    def test_converts_uuid_to_string(self, sample_pending_trade):
        """Should convert id to string."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["id"] == "f5f853ea-86d3-400a-baec-92c4ad22759a"
        assert isinstance(result["id"], str)

    def test_converts_datetime_to_iso_string(self, sample_pending_trade):
        """Should convert opened_at to created_at as ISO format string."""
        result = transform_pending_trade(sample_pending_trade)

        # Output field is created_at (derived from opened_at)
        assert "2026-01-08" in result["created_at"]
        assert isinstance(result["created_at"], str)

    def test_includes_all_expected_fields(self, sample_pending_trade):
        """Should include all expected fields in output."""
        result = transform_pending_trade(sample_pending_trade)

        # transform_pending_trade outputs minimal fields for pending trades
        expected_fields = [
            "id",
            "ticker",
            "direction",
            "status",
            "quantity",
            "limit_price",
            "price_profit_target",
            "price_stop_loss",
            "created_at",  # Derived from opened_at
        ]
        for field in expected_fields:
            assert field in result, f"Missing field: {field}"

    def test_handles_missing_optional_fields(self):
        """Should handle missing optional fields gracefully."""
        minimal_trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "MES1",
            "trading_account": "Test",
            "status": "pending",
        }

        result = transform_pending_trade(minimal_trade)

        assert result["id"] == "test-id"
        assert result["limit_price"] is None
        assert result["price_profit_target"] is None

    def test_normalizes_direction_to_long_short(self):
        """Should normalize bullish/bearish to long/short."""
        # Test bullish -> long
        trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "MES1",
            "trading_account": "Test",
            "status": "pending",
            "direction": "bullish",
        }
        result = transform_pending_trade(trade)
        assert result["direction"] == "long"

        # Test bearish -> short
        trade["direction"] = "bearish"
        result = transform_pending_trade(trade)
        assert result["direction"] == "short"

        # Test long stays long
        trade["direction"] = "long"
        result = transform_pending_trade(trade)
        assert result["direction"] == "long"


class TestTransformTargetFields:
    """Tests for transform_target_fields - extracts stop/target from exit_settings."""

    def test_extracts_from_static_price_format(self):
        """Should extract from standard stop_loss.static_price format."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"static_price": 5990.0},
                "take_profit": {"static_price": 6020.0},
            },
        }
        result = transform_target_fields(trade)

        assert result["price_stop_loss"] == 5990.0
        assert result["price_profit_target"] == 6020.0

    def test_extracts_from_scale_out_long(self):
        """Should compute prices from scale_out settings for long trades."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 10, "quantity": 5}],
                    "stop_loss_points": 10,
                }
            },
        }
        result = transform_target_fields(trade)

        # Long: target = entry + points, stop = entry - points
        assert result["price_profit_target"] == 6010.0  # 6000 + 10
        assert result["price_stop_loss"] == 5990.0  # 6000 - 10

    def test_extracts_from_scale_out_short(self):
        """Should compute prices from scale_out settings for short trades."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "short",
            "exit_settings": {
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 10, "quantity": 5}],
                    "stop_loss_points": 10,
                }
            },
        }
        result = transform_target_fields(trade)

        # Short: target = entry - points, stop = entry + points
        assert result["price_profit_target"] == 5990.0  # 6000 - 10
        assert result["price_stop_loss"] == 6010.0  # 6000 + 10

    def test_extracts_from_scale_out_bearish(self):
        """Should handle bearish direction same as short."""
        trade = {
            "entry_price": Decimal("6982.19"),
            "direction": "bearish",
            "exit_settings": {
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 20, "quantity": 5}],
                    "stop_loss_points": 10,
                }
            },
        }
        result = transform_target_fields(trade)

        # Bearish (short): target = entry - points, stop = entry + points
        assert result["price_profit_target"] == 6962.19  # 6982.19 - 20
        assert result["price_stop_loss"] == 6992.19  # 6982.19 + 10

    def test_static_price_takes_precedence_over_scale_out(self):
        """Should use static_price if both formats present."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"static_price": 5985.0},
                "take_profit": {"static_price": 6030.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 10, "quantity": 5}],
                    "stop_loss_points": 10,
                },
            },
        }
        result = transform_target_fields(trade)

        # Static prices should take precedence
        assert result["price_stop_loss"] == 5985.0
        assert result["price_profit_target"] == 6030.0

    def test_disabled_scale_out_not_used(self):
        """Should not extract from scale_out if enabled=False."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "scale_out": {
                    "enabled": False,
                    "targets": [{"points": 10, "quantity": 5}],
                    "stop_loss_points": 10,
                }
            },
        }
        result = transform_target_fields(trade)

        assert result["price_stop_loss"] is None
        assert result["price_profit_target"] is None

    def test_handles_json_string_exit_settings(self):
        """Should handle exit_settings as JSON string."""
        import json

        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": json.dumps(
                {
                    "scale_out": {
                        "enabled": True,
                        "targets": [{"points": 10, "quantity": 5}],
                        "stop_loss_points": 10,
                    }
                }
            ),
        }
        result = transform_target_fields(trade)

        assert result["price_profit_target"] == 6010.0
        assert result["price_stop_loss"] == 5990.0

    def test_handles_empty_exit_settings(self):
        """Should return None when exit_settings is empty."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": None,
        }
        result = transform_target_fields(trade)

        assert result["price_stop_loss"] is None
        assert result["price_profit_target"] is None
