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
    transform_partial_exit,
    transform_pending_trade,
    transform_scale_out_fields,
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
            "ticker": "MES",
            "direction": "short",  # New schema uses long/short
            "trading_account": "Brokerage",
            "status": "pending",
            "limit_price": Decimal("6940.00"),
            "entry_price": Decimal("6940.00"),
            "price_profit_target": Decimal("6905.00"),
            "price_stop_loss": Decimal("6950.00"),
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
        """Should convert opened_at to ISO format string."""
        result = transform_pending_trade(sample_pending_trade)

        assert "2026-01-08" in result["opened_at"]
        assert isinstance(result["opened_at"], str)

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
            "opened_at",
            "exit_reason",
            "exit_settings",
        ]
        for field in expected_fields:
            assert field in result, f"Missing field: {field}"

    def test_handles_missing_optional_fields(self):
        """Should handle missing optional fields gracefully."""
        minimal_trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "MES",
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
            "ticker": "MES",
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

    def test_extracts_stop_loss_from_stop_loss_initial(self):
        """Should compute stop_loss price from stop_loss.initial + entry + direction."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"initial": 10.0},
            },
        }
        result = transform_target_fields(trade)

        assert result["price_stop_loss"] == 5990.0  # 6000 - 10
        # No profit target without take_profit or scale_out
        assert result["price_profit_target"] is None

    def test_extracts_from_scale_out_long(self):
        """Should compute profit target from scale_out targets for long trades."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 10, "quantity": 5}],
                }
            },
        }
        result = transform_target_fields(trade)

        # Long: target = entry + points
        assert result["price_profit_target"] == 6010.0  # 6000 + 10
        # Stop loss comes from main stop_loss setting, not scale_out
        assert result["price_stop_loss"] is None

    def test_extracts_from_scale_out_short(self):
        """Should compute profit target from scale_out for short trades."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "short",
            "exit_settings": {
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 10, "quantity": 5}],
                }
            },
        }
        result = transform_target_fields(trade)

        # Short: target = entry - points
        assert result["price_profit_target"] == 5990.0  # 6000 - 10
        # Stop loss comes from main stop_loss setting, not scale_out
        assert result["price_stop_loss"] is None

    def test_extracts_from_scale_out_bearish(self):
        """Should handle bearish direction same as short."""
        trade = {
            "entry_price": Decimal("6982.19"),
            "direction": "bearish",
            "exit_settings": {
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 20, "quantity": 5}],
                }
            },
        }
        result = transform_target_fields(trade)

        # Bearish (short): target = entry - points
        assert result["price_profit_target"] == 6962.19  # 6982.19 - 20
        # Stop loss comes from main stop_loss setting, not scale_out
        assert result["price_stop_loss"] is None

    def test_stop_loss_with_scale_out_targets(self):
        """Should use stop_loss.initial for stop and scale_out for profit targets."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"initial": 15.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 10, "quantity": 5}],
                },
            },
        }
        result = transform_target_fields(trade)

        # Stop loss from stop_loss.initial: 6000 - 15
        assert result["price_stop_loss"] == 5985.0
        # Profit target from scale_out
        assert result["price_profit_target"] == 6010.0

    def test_disabled_scale_out_not_used(self):
        """Should not extract from scale_out if enabled=False."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "scale_out": {
                    "enabled": False,
                    "targets": [{"points": 10, "quantity": 5}],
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
                    }
                }
            ),
        }
        result = transform_target_fields(trade)

        assert result["price_profit_target"] == 6010.0
        # Stop loss comes from main stop_loss setting, not scale_out
        assert result["price_stop_loss"] is None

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

    def test_extracts_from_key_level_tp_long(self):
        """Resolved KL TP for long trade produces correct scale_out_targets and price_profit_target."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "take_profit": {
                    "key_level": {
                        "enabled": True,
                        "quantity": 2,
                        "target_price": 6018.75,
                        "target_points": 18.75,
                        "level_name": "prev_rth_high",
                        "level_price": 6018.75,
                    }
                }
            },
        }
        result = transform_target_fields(trade)

        assert result["scale_out_targets"] == [
            {"points": 18.75, "quantity": 2, "price": 6018.75, "level_name": "prev_rth_high"}
        ]
        assert result["price_profit_target"] == 6018.75

    def test_extracts_from_key_level_tp_short(self):
        """Resolved KL TP for short trade produces correct targets."""
        trade = {
            "entry_price": Decimal("6050.00"),
            "direction": "short",
            "exit_settings": {
                "take_profit": {
                    "key_level": {
                        "enabled": True,
                        "quantity": 1,
                        "target_price": 6030.50,
                        "target_points": 19.50,
                        "level_name": "settlement",
                        "level_price": 6030.50,
                    }
                }
            },
        }
        result = transform_target_fields(trade)

        assert result["scale_out_targets"] == [
            {"points": 19.50, "quantity": 1, "price": 6030.50, "level_name": "settlement"}
        ]
        assert result["price_profit_target"] == 6030.50

    def test_key_level_tp_config_only_ignored(self):
        """Config-only key_level (no target_points) produces no targets."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "take_profit": {
                    "key_level": {
                        "enabled": True,
                        "quantity": 1,
                    }
                }
            },
        }
        result = transform_target_fields(trade)

        assert result["scale_out_targets"] is None
        assert result["price_profit_target"] is None

    def test_key_level_tp_with_zone_health_adjustment(self):
        """Resolved target with zone_health uses target_price (adjusted), not level_price."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "take_profit": {
                    "key_level": {
                        "enabled": True,
                        "quantity": 2,
                        "target_price": 6015.00,
                        "target_points": 15.0,
                        "level_name": "fvg_zone_upper",
                        "level_price": 6020.00,
                        "zone_health": 0.75,
                    }
                }
            },
        }
        result = transform_target_fields(trade)

        assert result["scale_out_targets"] == [
            {"points": 15.0, "quantity": 2, "price": 6015.00, "level_name": "fvg_zone_upper"}
        ]
        assert result["price_profit_target"] == 6015.00

    def test_remainder_wins_profit_target_over_key_level_tp(self):
        """When both remainder and resolved KL TP exist, remainder wins for price_profit_target."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "take_profit": {
                    "remainder": {"enabled": True, "points": 30},
                    "key_level": {
                        "enabled": True,
                        "quantity": 2,
                        "target_price": 6018.75,
                        "target_points": 18.75,
                        "level_name": "prev_rth_high",
                        "level_price": 6018.75,
                    },
                }
            },
        }
        result = transform_target_fields(trade)

        # remainder sets price_profit_target (6000 + 30 = 6030)
        assert result["price_profit_target"] == 6030.0
        # KL TP still populates scale_out_targets
        assert result["scale_out_targets"] == [
            {"points": 18.75, "quantity": 2, "price": 6018.75, "level_name": "prev_rth_high"}
        ]

    def test_scale_out_overrides_remainder_profit_target(self):
        """When both remainder and scale_out exist, scale_out wins for price_profit_target."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "take_profit": {
                    "remainder": {"enabled": True, "points": 30},
                },
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 40, "quantity": 3}],
                },
            },
        }
        result = transform_target_fields(trade)

        # scale_out overrides remainder's price_profit_target
        assert result["price_profit_target"] == 6040.0
        assert result["scale_out_targets"] == [{"points": 40.0, "quantity": 3, "price": 6040.0}]

    def test_scale_out_overrides_key_level_tp(self):
        """When both KL TP and scale_out exist, scale_out wins (HLS has its own targets)."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "take_profit": {
                    "key_level": {
                        "enabled": True,
                        "quantity": 2,
                        "target_price": 6018.75,
                        "target_points": 18.75,
                        "level_name": "prev_rth_high",
                        "level_price": 6018.75,
                    }
                },
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 40, "quantity": 3}],
                },
            },
        }
        result = transform_target_fields(trade)

        # scale_out overwrites the KL TP targets
        assert result["scale_out_targets"] == [{"points": 40.0, "quantity": 3, "price": 6040.0}]
        assert result["price_profit_target"] == 6040.0


class TestTransformPartialExit:
    """Tests for transform_partial_exit function."""

    @pytest.fixture
    def sample_exit_row(self):
        """Sample trade_exits row from database."""
        from uuid import uuid4

        return {
            "id": uuid4(),
            "trade_id": uuid4(),
            "exit_sequence": 1,
            "quantity": 5,
            "exit_price": Decimal("6010.25"),
            "exit_reason": "remainder_tp",
            "pnl_points": Decimal("10.25"),
            "closed_at": datetime(2026, 1, 29, 10, 15, 0, tzinfo=pytz.UTC),
            "created_at": datetime(2026, 1, 29, 10, 15, 0, tzinfo=pytz.UTC),
        }

    def test_transforms_all_fields(self, sample_exit_row):
        """Should transform all fields correctly."""
        result = transform_partial_exit(sample_exit_row)

        assert result["sequence"] == 1
        assert result["quantity"] == 5
        assert result["exit_price"] == 6010.25
        assert result["exit_reason"] == "remainder_tp"
        assert result["points"] == 10.25
        # pnl_dollars computed: pnl_points * contract_multiplier * quantity = 10.25 * 1 * 5
        assert result["pnl_dollars"] == 51.25
        assert "2026-01-29" in result["closed_at"]

    def test_transforms_with_contract_multiplier(self, sample_exit_row):
        """Should compute pnl_dollars using contract_multiplier."""
        # MES multiplier = 5
        result = transform_partial_exit(sample_exit_row, contract_multiplier=5)

        assert result["points"] == 10.25
        # pnl_dollars = 10.25 * 5 * 5 = 256.25
        assert result["pnl_dollars"] == 256.25

    def test_converts_decimal_to_float(self, sample_exit_row):
        """Should convert Decimal fields to float."""
        result = transform_partial_exit(sample_exit_row)

        assert isinstance(result["exit_price"], float)
        assert isinstance(result["points"], float)
        assert isinstance(result["pnl_dollars"], (int, float))

    def test_converts_datetime_to_iso(self, sample_exit_row):
        """Should convert closed_at to ISO string."""
        result = transform_partial_exit(sample_exit_row)

        assert isinstance(result["closed_at"], str)
        assert "T" in result["closed_at"]  # ISO format has T separator

    def test_returns_typed_dict(self, sample_exit_row):
        """Should return dict with expected keys."""
        result = transform_partial_exit(sample_exit_row)

        expected_keys = {
            "sequence",
            "quantity",
            "exit_price",
            "exit_reason",
            "points",
            "pnl_dollars",
            "closed_at",
        }
        assert set(result.keys()) == expected_keys


class TestTransformScaleOutFields:
    """Tests for transform_scale_out_fields function."""

    @pytest.fixture
    def sample_trade(self):
        """Sample trade row with scale-out fields."""
        from uuid import uuid4

        return {
            "id": uuid4(),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 5,
        }

    @pytest.fixture
    def sample_exits(self):
        """Sample partial exits."""
        from uuid import uuid4

        trade_id = uuid4()
        return [
            {
                "id": uuid4(),
                "trade_id": trade_id,
                "exit_sequence": 1,
                "quantity": 5,
                "exit_price": Decimal("6010.25"),
                "exit_reason": "remainder_tp",
                "pnl_points": Decimal("10.25"),
                "closed_at": datetime(2026, 1, 29, 10, 15, 0, tzinfo=pytz.UTC),
                "created_at": datetime(2026, 1, 29, 10, 15, 0, tzinfo=pytz.UTC),
            }
        ]

    def test_transforms_basic_fields(self, sample_trade):
        """Should include initial_quantity, remaining_quantity."""
        result = transform_scale_out_fields(sample_trade)

        assert result["initial_quantity"] == 10
        assert result["remaining_quantity"] == 5

    def test_includes_partial_exits_when_provided(self, sample_trade, sample_exits):
        """Should include partial_exits and realized_pnl_dollars when exits provided."""
        # sample_trade has no ticker, so multiplier defaults to 1
        # pnl_dollars = pnl_points(10.25) * multiplier(1) * quantity(5) = 51.25
        result = transform_scale_out_fields(sample_trade, sample_exits)

        assert "partial_exits" in result
        assert len(result["partial_exits"]) == 1
        assert result["partial_exits"][0]["sequence"] == 1
        assert result["realized_pnl_dollars"] == 51.25

    def test_no_partial_exits_when_none(self, sample_trade):
        """Should not include partial_exits when None provided."""
        result = transform_scale_out_fields(sample_trade, None)

        assert "partial_exits" not in result
        assert "realized_pnl_dollars" not in result

    def test_calculates_realized_pnl_sum(self, sample_trade):
        """Should sum computed pnl_dollars from all exits."""
        from uuid import uuid4

        trade_id = uuid4()
        exits = [
            {
                "id": uuid4(),
                "trade_id": trade_id,
                "exit_sequence": 1,
                "quantity": 3,
                "exit_price": Decimal("6010.00"),
                "exit_reason": "remainder_tp",
                "pnl_points": Decimal("10.00"),
                "closed_at": datetime.now(pytz.UTC),
                "created_at": datetime.now(pytz.UTC),
            },
            {
                "id": uuid4(),
                "trade_id": trade_id,
                "exit_sequence": 2,
                "quantity": 3,
                "exit_price": Decimal("6020.00"),
                "exit_reason": "remainder_tp",
                "pnl_points": Decimal("20.00"),
                "closed_at": datetime.now(pytz.UTC),
                "created_at": datetime.now(pytz.UTC),
            },
        ]

        # No ticker on sample_trade -> multiplier defaults to 1
        # exit1: 10.0 * 1 * 3 = 30.0, exit2: 20.0 * 1 * 3 = 60.0, total = 90.0
        result = transform_scale_out_fields(sample_trade, exits)

        assert result["realized_pnl_dollars"] == 90.0

    def test_falls_back_to_quantity_when_missing(self):
        """Should use quantity if initial/remaining not set."""
        trade = {"quantity": 10}

        result = transform_scale_out_fields(trade)

        assert result["initial_quantity"] == 10
        assert result["remaining_quantity"] == 10

    def test_remaining_quantity_zero_not_treated_as_falsy(self):
        """remaining_quantity=0 (fully closed) must not fall back to initial_quantity."""
        trade = {"quantity": 5, "initial_quantity": 5, "remaining_quantity": 0}

        result = transform_scale_out_fields(trade)

        assert result["remaining_quantity"] == 0


class TestTransformPendingTradeScaleOut:
    """Tests for initial_quantity in transform_pending_trade."""

    def test_includes_initial_quantity(self):
        """Should include initial_quantity in output."""
        trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "MES",
            "trading_account": "Test",
            "status": "pending",
            "quantity": 10,
            "initial_quantity": 10,
        }

        result = transform_pending_trade(trade)

        assert result["initial_quantity"] == 10

    def test_initial_quantity_falls_back_to_quantity(self):
        """Should use quantity if initial_quantity not set."""
        trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "MES",
            "trading_account": "Test",
            "status": "pending",
            "quantity": 5,
        }

        result = transform_pending_trade(trade)

        assert result["initial_quantity"] == 5
