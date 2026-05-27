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
    transform_base_trade_fields,
    transform_partial_exit,
    transform_pending_trade,
    transform_partial_exit_fields,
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
        """Sample pending trade record from database (TradeRowWithContext shape)."""
        return {
            "id": "f5f853ea-86d3-400a-baec-92c4ad22759a",
            "opened_at": datetime(2026, 1, 8, 18, 40, 51, tzinfo=pytz.UTC),
            "ticker": "MES",
            "direction": "short",
            "trading_account": "Brokerage",
            "status": "pending",
            "limit_price": Decimal("6940.00"),
            "entry_price": Decimal("6940.00"),
            "exit_settings": {
                "stop_loss": {"price": 6950.0},
                "targets": [
                    {
                        "points": 35.0,
                        "quantity": 1,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    }
                ],
            },
            "tags": "",
            "manual": True,
            "quantity": 1,
            "initial_quantity": 1,
            "tighter_stop_triggered": False,
            "qualification_details": {"boost": 5},
            "qualification_trace": None,
            "alert_source": None,
            "tv_alert_message": None,
            "price_source": "live",
            "backtest_run_id": None,
        }

    def test_converts_decimal_limit_price_to_float(self, sample_pending_trade):
        """Should convert Decimal limit_price to float."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["limit_price"] == 6940.0
        assert isinstance(result["limit_price"], float)

    def test_includes_initial_quantity(self, sample_pending_trade):
        """Should include initial_quantity in output (post-migration 145, quantity column dropped)."""
        sample_pending_trade["initial_quantity"] = 2
        result = transform_pending_trade(sample_pending_trade)

        assert result["initial_quantity"] == 2

    def test_extracts_stop_loss_from_exit_settings(self, sample_pending_trade):
        """Should extract stop loss from exit_settings via transform_target_fields."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["stop"]["price"] == 6950.0
        assert isinstance(result["stop"]["price"], float)

    def test_extracts_targets_from_exit_settings(self, sample_pending_trade):
        """Should extract targets from exit_settings via transform_target_fields."""
        result = transform_pending_trade(sample_pending_trade)

        assert result["targets"] is not None
        assert len(result["targets"]) == 1
        assert result["targets"][0]["points"] == 35.0

    def test_handles_null_exit_settings(self, sample_pending_trade):
        """Should handle None exit_settings."""
        sample_pending_trade["exit_settings"] = None
        result = transform_pending_trade(sample_pending_trade)

        assert result["stop"] is None
        assert result["targets"] is None

    def test_pending_approval_falls_back_to_entry_price_when_limit_null(self, sample_pending_trade):
        """pending_approval rows have no keryx_orders entry leg yet, so the
        LATERAL join returns NULL for limit_price. The transformer must fall
        back to entry_price so the card shows the proposed limit instead of "—".
        """
        sample_pending_trade["status"] = "pending_approval"
        sample_pending_trade["limit_price"] = None
        sample_pending_trade["entry_price"] = Decimal("21450.00")

        result = transform_pending_trade(sample_pending_trade)

        assert result["limit_price"] == 21450.0, (
            "pending_approval with limit_price=None must fall back to entry_price; "
            f"got {result['limit_price']!r}"
        )
        assert isinstance(result["limit_price"], float)

    def test_pending_status_does_not_fall_back_to_entry_price(self, sample_pending_trade):
        """For regular 'pending' trades, a null limit_price must stay null —
        falling back would mask a missing keryx_orders entry leg (a bug)."""
        sample_pending_trade["status"] = "pending"
        sample_pending_trade["limit_price"] = None
        sample_pending_trade["entry_price"] = Decimal("21450.00")

        result = transform_pending_trade(sample_pending_trade)

        assert result["limit_price"] is None, (
            "Regular pending with limit_price=None must NOT fall back to entry_price "
            f"(would hide a missing keryx_orders leg); got {result['limit_price']!r}"
        )

    def test_pending_approval_with_explicit_limit_price_does_not_overwrite(
        self, sample_pending_trade
    ):
        """If limit_price IS set on a pending_approval row (e.g. after the operator
        approved and a keryx_orders entry leg was written), the explicit value wins
        over the entry_price fallback."""
        sample_pending_trade["status"] = "pending_approval"
        sample_pending_trade["limit_price"] = Decimal("21425.50")
        sample_pending_trade["entry_price"] = Decimal("21450.00")

        result = transform_pending_trade(sample_pending_trade)

        assert result["limit_price"] == 21425.50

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
        """Should include base trade fields, target fields, and pending-specific fields."""
        result = transform_pending_trade(sample_pending_trade)

        expected_fields = [
            # From transform_base_trade_fields
            "id",
            "ticker",
            "direction",
            "status",
            "initial_quantity",
            "opened_at",
            "entry_price",
            "trading_account",
            "trade_mode",
            "manual",
            # From transform_target_fields
            "price_profit_target",
            "stop",
            "targets",
            # Pending-specific
            "limit_price",
            "exit_reason",
            # Zeroed P&L
            "points",
            "pnl_pct",
            "pnl_dollars",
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
            "direction": "long",
            "entry_price": Decimal("6950.00"),
        }

        result = transform_pending_trade(minimal_trade)

        assert result["id"] == "test-id"
        assert result["limit_price"] is None
        assert result["price_profit_target"] is None
        assert result["stop"] is None

    def test_normalizes_direction_to_long_short(self):
        """Should normalize bullish/bearish to long/short."""
        base = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "MES",
            "trading_account": "Test",
            "status": "pending",
            "entry_price": Decimal("6950.00"),
        }

        # Test bullish -> long
        trade = {**base, "direction": "bullish"}
        result = transform_pending_trade(trade)
        assert result["direction"] == "long"

        # Test bearish -> short
        trade = {**base, "direction": "bearish"}
        result = transform_pending_trade(trade)
        assert result["direction"] == "short"

        # Test long stays long
        trade = {**base, "direction": "long"}
        result = transform_pending_trade(trade)
        assert result["direction"] == "long"


class TestTransformTargetFields:
    """Tests for transform_target_fields - extracts stop/target from exit_settings."""

    def test_extracts_stop_loss_from_stop_loss_price(self):
        """Should read stop_loss.price directly (resolved absolute price)."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"price": 5990.0},
            },
        }
        result = transform_target_fields(trade)

        assert result["stop"]["price"] == 5990.0
        assert result["price_profit_target"] is None
        assert result["targets"] is None

    def test_prefers_sl_broker_aux_price_over_exit_settings(self):
        """When the repo surfaces ``sl_broker_aux_price`` (broker mirror
        COALESCEd against keryx intent), the transformer must use it as
        the canonical SL price.

        Operator edits SL via Keryx UI or IBKR mobile → reconciler refreshes
        ``ibkr_orders.aux_price`` → repo COALESCE picks it up; the
        at-creation ``exit_settings.stop_loss.price`` template stays stale.
        """
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"price": 5990.0, "level": "stale-template"},
            },
            "sl_broker_aux_price": 5985.0,
        }
        result = transform_target_fields(trade)

        assert result["stop"]["price"] == 5985.0

    def test_sl_from_ibkr_flag_propagates(self):
        """Stop.from_ibkr is set when the repo signals broker/intent divergence —
        the trigger for the 'Custom (from IBKR)' label on the trade card.
        """
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"price": 5990.0, "level": "POC"},
            },
            "sl_broker_aux_price": 5982.5,
            "sl_from_ibkr": True,
        }
        result = transform_target_fields(trade)

        assert result["stop"]["price"] == 5982.5
        assert result["stop"]["from_ibkr"] is True

    def test_sl_from_ibkr_defaults_false(self):
        """Stop.from_ibkr is False when intent and broker agree (Keryx-side edit
        or no divergence at all)."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"price": 5990.0, "level": "POC"},
            },
            "sl_broker_aux_price": 5985.0,
            "sl_from_ibkr": False,
        }
        result = transform_target_fields(trade)
        assert result["stop"]["from_ibkr"] is False

    def test_tp_from_ibkr_flag_propagates_per_rank(self):
        """tp{1,2}_from_ibkr lifts into the per-target from_ibkr flag, indexed
        by JSONB array position (== tp_rank - 1).
        """
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {"points": 10.0, "quantity": 1, "level": "POC", "status": "pending"},
                    {"points": 25.0, "quantity": 1, "level": "D8EMA", "status": "pending"},
                ]
            },
            "tp1_broker_price": 6012.5,
            "tp1_from_ibkr": True,
            "tp2_broker_price": 6025.0,
            "tp2_from_ibkr": False,
        }
        result = transform_target_fields(trade)
        assert result["targets"][0]["from_ibkr"] is True
        assert result["targets"][1]["from_ibkr"] is False


class TestTransformTargetPointsRecomputedFromBrokerPrice:
    """When the broker's mirror carries an operator-edited TP price that
    diverges from the at-creation target.points sentinel, the displayed
    (price, points) pair MUST stay consistent — points has to be derived
    from the broker price + entry, not echoed from the stale placeholder.

    Repro: 2026-05-27 trade bf2452b0 TP2. The trade was a MNQ short with
    entry 30005 and a placeholder target carrying points=1500 (the
    "never-trigger" sentinel at $28505). Operator edited the broker LMT
    to $29940 via IBKR mobile. The trade card rendered "+1500 pts at
    $29940" — the price was right but the points label was the stale
    placeholder. Real value was +65 pts.
    """

    def test_long_tp_broker_edit_recomputes_points(self):
        """Long trade. Placeholder points 1500 (sentinel) overridden by a
        broker-edited TP price → points recomputed as (broker - entry)."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 1500.0,
                        "quantity": 1,
                        "level": "placeholder",
                        "origin": "placeholder",
                        "status": "pending",
                    },
                ]
            },
            "tp1_broker_price": 6065.0,
            "tp1_from_ibkr": True,
            "tp1_broker_status": "Submitted",
        }
        result = transform_target_fields(trade)
        target = result["targets"][0]
        assert target["price"] == 6065.0, "price must reflect the broker mirror"
        assert target["points"] == 65.0, (
            f"points must be recomputed from (broker_price - entry_price) for long; "
            f"got {target['points']} expected 65.0"
        )
        assert target["from_ibkr"] is True

    def test_short_tp_broker_edit_recomputes_points(self):
        """Short trade. Reproduces the bf2452b0 shape exactly: entry
        30005, placeholder points 1500, broker mirror $29940."""
        trade = {
            "entry_price": Decimal("30005.00"),
            "direction": "short",
            "exit_settings": {
                "targets": [
                    {
                        "points": 1500.0,
                        "quantity": 1,
                        "level": "placeholder",
                        "origin": "placeholder",
                        "status": "pending",
                    },
                ]
            },
            "tp1_broker_price": 29940.0,
            "tp1_from_ibkr": True,
            "tp1_broker_status": "Submitted",
        }
        result = transform_target_fields(trade)
        target = result["targets"][0]
        assert target["price"] == 29940.0
        assert target["points"] == 65.0, (
            f"points must be recomputed from (entry_price - broker_price) for short; "
            f"got {target['points']} expected 65.0"
        )

    def test_no_broker_price_leaves_points_from_intent(self):
        """When there's no broker mirror (pre-placement, or pending entry
        with no children yet), the at-creation points carries the display
        and the price derives from entry + points."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "POC",
                        "status": "pending",
                    },
                ]
            },
            # No tp1_broker_price — pre-placement row.
        }
        result = transform_target_fields(trade)
        target = result["targets"][0]
        assert target["points"] == 10.0
        assert target["price"] == 6010.0
        assert target["from_ibkr"] is False

    def test_broker_price_equals_intent_still_recomputes_consistent_points(self):
        """Sanity case: even when broker price matches what the placeholder
        would have computed, the recompute path produces the same number
        — no observable change for Keryx-side modifies that push intent
        and broker in lockstep."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 1,
                        "level": "POC",
                        "status": "pending",
                    },
                ]
            },
            "tp1_broker_price": 6010.0,
            "tp1_from_ibkr": False,  # Keryx-side modify: broker == intent
            "tp1_broker_status": "Submitted",
        }
        result = transform_target_fields(trade)
        target = result["targets"][0]
        assert target["price"] == 6010.0
        assert target["points"] == 10.0


class TestTransformTargetStatusFromBroker:
    """B5: target.status reflects ibkr_orders.status (broker truth) when
    present, not the JSONB intent. A Cancelled bracket child can't fill,
    so it shouldn't be listed as 'pending' on the trade card."""

    def _trade(self, tp1_status, tp2_status, jsonb_status="pending"):
        return {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {"points": 10.0, "quantity": 1, "level": "POC", "status": jsonb_status},
                    {"points": 25.0, "quantity": 1, "level": "D8EMA", "status": jsonb_status},
                ]
            },
            "tp1_broker_status": tp1_status,
            "tp2_broker_status": tp2_status,
        }

    def test_broker_filled_maps_to_filled(self):
        result = transform_target_fields(self._trade("Filled", "Submitted"))
        assert result["targets"][0]["status"] == "filled"
        assert result["targets"][1]["status"] == "pending"

    def test_broker_cancelled_maps_to_cancelled(self):
        result = transform_target_fields(self._trade("Filled", "Cancelled"))
        assert result["targets"][0]["status"] == "filled"
        assert result["targets"][1]["status"] == "cancelled"

    def test_broker_api_cancelled_maps_to_cancelled(self):
        result = transform_target_fields(self._trade("Submitted", "ApiCancelled"))
        assert result["targets"][1]["status"] == "cancelled"

    def test_broker_inactive_maps_to_cancelled(self):
        result = transform_target_fields(self._trade("Submitted", "Inactive"))
        assert result["targets"][1]["status"] == "cancelled"

    def test_broker_presubmitted_maps_to_pending(self):
        result = transform_target_fields(self._trade("PreSubmitted", "Submitted"))
        assert result["targets"][0]["status"] == "pending"
        assert result["targets"][1]["status"] == "pending"

    def test_broker_null_falls_back_to_jsonb_intent(self):
        result = transform_target_fields(self._trade(None, None, jsonb_status="filled"))
        assert result["targets"][0]["status"] == "filled"
        assert result["targets"][1]["status"] == "filled"

    def test_broker_null_default_jsonb_is_pending(self):
        result = transform_target_fields(self._trade(None, None))
        assert result["targets"][0]["status"] == "pending"
        assert result["targets"][1]["status"] == "pending"

    def test_falls_back_to_exit_settings_when_broker_missing(self):
        """Legacy rows without any keryx_orders/ibkr_orders rows must still
        render from the at-creation exit_settings template.
        """
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"price": 5990.0},
            },
            # No sl_broker_aux_price — pre-migration row.
        }
        result = transform_target_fields(trade)

        assert result["stop"]["price"] == 5990.0

    def test_extracts_targets_long(self):
        """Should compute profit target from targets[] for long trades."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 5,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    },
                ]
            },
        }
        result = transform_target_fields(trade)

        assert result["price_profit_target"] == 6010.0
        assert len(result["targets"]) == 1
        assert result["targets"][0]["price"] == 6010.0
        assert result["targets"][0]["level"]["name"] == "custom"
        assert result["stop"] is None

    def test_extracts_targets_short(self):
        """Should compute profit target from targets[] for short trades."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "short",
            "exit_settings": {
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 5,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    },
                ]
            },
        }
        result = transform_target_fields(trade)

        assert result["price_profit_target"] == 5990.0

    def test_extracts_targets_bearish(self):
        """Should handle bearish direction same as short."""
        trade = {
            "entry_price": Decimal("6982.19"),
            "direction": "bearish",
            "exit_settings": {
                "targets": [
                    {"points": 20.0, "quantity": 5, "level": "custom", "status": "pending"},
                ]
            },
        }
        result = transform_target_fields(trade)

        assert result["price_profit_target"] == 6962.19

    def test_stop_loss_with_targets(self):
        """Should use stop_loss.price for stop and targets[] for profit targets."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"price": 5985.0},
                "targets": [
                    {
                        "points": 10.0,
                        "quantity": 5,
                        "level": "D21EMA",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            },
        }
        result = transform_target_fields(trade)

        assert result["stop"]["price"] == 5985.0
        assert result["price_profit_target"] == 6010.0

    def test_prefers_tp_broker_prices_over_points_derivation(self):
        """``tp{1,2}_broker_price`` (broker mirror COALESCEd with intent)
        overrides the entry+points derivation when present, irrespective of
        what level name the JSONB target carries.

        Production target levels are structural ("POC", "D8EMA", "VAH",
        "fallback") — never "tp1"/"tp2" — so the broker overlay must key
        on JSONB array position (which matches BracketController's
        tp_rank = i+1 assignment), not on `target.level`.
        """
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {"points": 10.0, "quantity": 1, "level": "POC", "status": "pending"},
                    {"points": 25.0, "quantity": 1, "level": "D8EMA", "status": "pending"},
                ]
            },
            "tp1_broker_price": 6012.5,  # operator moved it +2.5
            "tp2_broker_price": 6027.0,  # operator moved it +2.0
        }
        result = transform_target_fields(trade)

        assert result["targets"][0]["price"] == 6012.5
        assert result["targets"][1]["price"] == 6027.0

    def test_tp_broker_overlay_works_for_fallback_level_name(self):
        """Regression: the overlay must map by tp_rank/index, not by level
        string. ``level: 'fallback'`` is the canonical name when no key
        level was found at trade creation — and it's still TP slot 1.
        """
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {"points": 10.0, "quantity": 1, "level": "fallback", "status": "pending"},
                ]
            },
            "tp1_broker_price": 6012.5,
        }
        result = transform_target_fields(trade)

        assert result["targets"][0]["price"] == 6012.5

    def test_tp_remainder_falls_through_to_points(self):
        """Remainder targets have no bracket, so no broker price exists —
        they must continue to render via entry+points even when the
        adjacent broker slot reports a price.
        """
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {"points": 10.0, "quantity": 1, "level": "POC", "status": "pending"},
                    {"points": 50.0, "quantity": 1, "level": "remainder", "status": "pending"},
                ]
            },
            "tp1_broker_price": 6012.5,
            "tp2_broker_price": 6049.0,  # phantom — remainder must ignore this
        }
        result = transform_target_fields(trade)

        assert result["targets"][0]["price"] == 6012.5
        assert result["targets"][1]["price"] == 6050.0

    def test_filled_targets_included_with_status(self):
        """Filled targets are included so closed trade cards can show them."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {"points": 10.0, "quantity": 3, "level": "POC", "status": "filled"},
                    {"points": 40.0, "quantity": 3, "level": "custom", "status": "pending"},
                ]
            },
        }
        result = transform_target_fields(trade)

        assert len(result["targets"]) == 2
        assert result["targets"][0]["level"]["name"] == "POC"
        assert result["targets"][0]["status"] == "filled"
        assert result["targets"][1]["level"]["name"] == "custom"
        assert result["targets"][1]["status"] == "pending"
        # price_profit_target uses the first target (filled POC)
        assert result["price_profit_target"] == 6010.0

    def test_handles_json_string_exit_settings(self):
        """Should handle exit_settings as JSON string."""
        import json

        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": json.dumps(
                {
                    "targets": [
                        {"points": 10.0, "quantity": 5, "level": "custom", "status": "pending"},
                    ]
                }
            ),
        }
        result = transform_target_fields(trade)

        assert result["price_profit_target"] == 6010.0
        assert result["stop"] is None

    def test_handles_empty_exit_settings(self):
        """Should return None when exit_settings is empty."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": None,
        }
        result = transform_target_fields(trade)

        assert result["stop"] is None
        assert result["price_profit_target"] is None
        assert result["targets"] is None

    def test_multiple_targets_first_sets_profit_target(self):
        """Price profit target comes from first (closest) target."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 3,
                        "level": "POC",
                        "origin": "auto",
                        "status": "pending",
                    },
                    {
                        "points": 60.0,
                        "quantity": 3,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    },
                    {
                        "points": 100.0,
                        "quantity": 0,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    },
                ]
            },
        }
        result = transform_target_fields(trade)

        assert result["price_profit_target"] == 6020.0
        assert len(result["targets"]) == 3
        assert result["targets"][0]["level"]["name"] == "POC"
        assert result["targets"][1]["level"]["name"] == "custom"
        assert result["targets"][2]["level"]["name"] == "remainder"

    def test_targets_include_level_and_origin(self):
        """Output targets include level, origin, and status fields."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 3,
                        "level": "rvw_w",
                        "origin": "auto",
                        "status": "pending",
                    },
                ]
            },
        }
        result = transform_target_fields(trade)

        t = result["targets"][0]
        assert t["level"]["name"] == "rvw_w"
        assert t["origin"] == "auto"
        assert t["status"] == "pending"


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
            "exit_reason": "tp:remainder",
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
        assert result["exit_reason"] == "tp:remainder"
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


class TestTransformPartialExitFields:
    """Tests for transform_partial_exit_fields function."""

    @pytest.fixture
    def sample_trade(self):
        """Sample trade row with partial exit fields."""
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
                "exit_reason": "tp:remainder",
                "pnl_points": Decimal("10.25"),
                "closed_at": datetime(2026, 1, 29, 10, 15, 0, tzinfo=pytz.UTC),
                "created_at": datetime(2026, 1, 29, 10, 15, 0, tzinfo=pytz.UTC),
            }
        ]

    def test_transforms_basic_fields(self, sample_trade):
        """Should include initial_quantity, remaining_quantity."""
        result = transform_partial_exit_fields(sample_trade)

        assert result["initial_quantity"] == 10
        assert result["remaining_quantity"] == 5

    def test_includes_partial_exits_when_provided(self, sample_trade, sample_exits):
        """Should include partial_exits and realized_pnl_dollars when exits provided."""
        # sample_trade has no ticker, so multiplier defaults to 1
        # pnl_dollars = pnl_points(10.25) * multiplier(1) * quantity(5) = 51.25
        result = transform_partial_exit_fields(sample_trade, sample_exits)

        assert "partial_exits" in result
        assert len(result["partial_exits"]) == 1
        assert result["partial_exits"][0]["sequence"] == 1
        assert result["realized_pnl_dollars"] == 51.25

    def test_no_partial_exits_when_none(self, sample_trade):
        """Should not include partial_exits when None provided."""
        result = transform_partial_exit_fields(sample_trade, None)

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
                "exit_reason": "tp:remainder",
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
                "exit_reason": "tp:remainder",
                "pnl_points": Decimal("20.00"),
                "closed_at": datetime.now(pytz.UTC),
                "created_at": datetime.now(pytz.UTC),
            },
        ]

        # No ticker on sample_trade -> multiplier defaults to 1
        # exit1: 10.0 * 1 * 3 = 30.0, exit2: 20.0 * 1 * 3 = 60.0, total = 90.0
        result = transform_partial_exit_fields(sample_trade, exits)

        assert result["realized_pnl_dollars"] == 90.0

    def test_defaults_to_one_when_initial_quantity_missing(self):
        """Should default initial_quantity to 1 when missing (post-migration 145, quantity column dropped)."""
        trade: dict = {}

        result = transform_partial_exit_fields(trade)

        assert result["initial_quantity"] == 1
        assert result["remaining_quantity"] == 1

    def test_remaining_quantity_zero_not_treated_as_falsy(self):
        """remaining_quantity=0 (fully closed) must not fall back to initial_quantity."""
        trade = {"initial_quantity": 5, "remaining_quantity": 0}

        result = transform_partial_exit_fields(trade)

        assert result["remaining_quantity"] == 0


class TestTransformPendingTradePartialExit:
    """Tests for initial_quantity in transform_pending_trade."""

    def test_includes_initial_quantity(self):
        """Should include initial_quantity in output."""
        trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "MES",
            "trading_account": "Test",
            "status": "pending",
            "direction": "long",
            "entry_price": Decimal("6950.00"),
            "quantity": 10,
            "initial_quantity": 10,
        }

        result = transform_pending_trade(trade)

        assert result["initial_quantity"] == 10

    def test_initial_quantity_defaults_to_one_when_missing(self):
        """Should default initial_quantity to 1 when missing (post-migration 145, quantity column dropped)."""
        trade = {
            "id": "test-id",
            "opened_at": datetime.now(pytz.UTC),
            "ticker": "MES",
            "trading_account": "Test",
            "status": "pending",
            "direction": "long",
            "entry_price": Decimal("6950.00"),
        }

        result = transform_pending_trade(trade)

        assert result["initial_quantity"] == 1


class TestTransformBaseTradeFieldsTvid:
    """Tests for tvid field in transform_base_trade_fields output."""

    @pytest.fixture
    def sample_trade(self):
        return {
            "id": "f5f853ea-86d3-400a-baec-92c4ad22759a",
            "opened_at": datetime(2026, 1, 8, 18, 40, 51, tzinfo=pytz.UTC),
            "ticker": "MES",
            "direction": "long",
            "trading_account": "Paper",
            "entry_price": Decimal("6050.00"),
            "tighter_stop_triggered": False,
            "manual": False,
            "qualification_details": None,
            "qualification_trace": None,
            "alert_source": "REV",
            "price_source": "live",
            "quantity": 2,
            "initial_quantity": 2,
            "tags": None,
        }

    def test_tvid_from_alert_tvid_column(self, sample_trade):
        """Should use alert_tvid column directly."""
        sample_trade["alert_tvid"] = "384729"
        result = transform_base_trade_fields(sample_trade)
        assert result["trade_alert"]["tvid"] == "384729"
        assert result["trade_alert"]["source"] == "REV"

    def test_tvid_default_when_no_alert_tvid(self, sample_trade):
        """Should default to '000000' when alert_tvid is absent."""
        result = transform_base_trade_fields(sample_trade)
        assert result["trade_alert"]["tvid"] == "000000"

    def test_zone_tvid_from_column(self, sample_trade):
        """Should include zone_tvid from the column."""
        sample_trade["zone_tvid"] = "654321"
        result = transform_base_trade_fields(sample_trade)
        assert result["trade_alert"]["zone_tvid"] == "654321"

    def test_zone_tvid_null_when_absent(self, sample_trade):
        """Should be None when zone_tvid column is absent."""
        result = transform_base_trade_fields(sample_trade)
        assert result["trade_alert"]["zone_tvid"] is None

    def test_tvid_default_when_message_has_no_tvid(self, sample_trade):
        """Should default to '000000' when message lacks TVID."""
        sample_trade["tv_alert_message"] = "REV|MES|bullish|Pinbar|6050"
        result = transform_base_trade_fields(sample_trade)
        assert result["trade_alert"]["tvid"] == "000000"


class TestTargetTvidPassthrough:
    """Tests for per-target TVID in transform_target_fields output."""

    def test_target_tvid_passed_through(self):
        """Target with tvid in exit_settings flows to output."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 3,
                        "level": "fvg_supply_bottom",
                        "origin": "auto",
                        "status": "pending",
                        "tvid": "785975",
                    },
                ]
            },
        }
        result = transform_target_fields(trade)
        assert result["targets"][0]["level"]["tvid"] == "785975"

    def test_target_without_tvid_omits_field(self):
        """Target without tvid should not include it in output."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 3,
                        "level": "D21EMA",
                        "origin": "auto",
                        "status": "pending",
                    },
                ]
            },
        }
        result = transform_target_fields(trade)
        assert "tvid" not in result["targets"][0]["level"]

    def test_stop_tvid_passed_through(self):
        """Stop loss with tvid for FVG zone boundary flows to output."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {
                    "price": 5990.0,
                    "level": "fvg_demand_top",
                    "tvid": "790125",
                },
            },
        }
        result = transform_target_fields(trade)
        assert result["stop"]["tvid"] == "790125"

    def test_stop_tvid_none_when_absent(self):
        """Stop without tvid should return None for stop_tvid."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"price": 5990.0, "level": "D21EMA"},
            },
        }
        result = transform_target_fields(trade)
        assert result["stop"]["tvid"] is None

    def test_stop_level_passed_through(self):
        """Stop with named level flows to stop.level."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {"price": 5990.0, "level": "fvg_demand_top"},
            },
        }
        result = transform_target_fields(trade)
        assert result["stop"]["level"] == "fvg_demand_top"
        assert result["stop"]["price"] == 5990.0

    def test_stop_updated_at_mapped_from_level_updated_at(self):
        """stop.updated_at maps from exit_settings stop_loss.level_updated_at."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {
                    "price": 5990.0,
                    "level": "5m_vwap",
                    "level_updated_at": "2026-03-13T14:30:00+00:00",
                },
            },
        }
        result = transform_target_fields(trade)
        assert result["stop"]["updated_at"] == "2026-03-13T14:30:00+00:00"
        assert result["stop"]["level"] == "5m_vwap"

    def test_stop_full_nested_object(self):
        """Stop with all fields produces complete nested object."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "stop_loss": {
                    "price": 5985.0,
                    "level": "fvg_supply_bottom",
                    "tvid": "123456",
                    "level_updated_at": "2026-03-13T10:00:00+00:00",
                },
            },
        }
        result = transform_target_fields(trade)
        stop = result["stop"]
        assert stop["price"] == 5985.0
        assert stop["level"] == "fvg_supply_bottom"
        assert stop["tvid"] == "123456"
        assert stop["updated_at"] == "2026-03-13T10:00:00+00:00"


class TestTargetLevelUpdatedAt:
    """Tests for target.level.updated_at in transform_target_fields."""

    def test_target_level_updated_at_included(self):
        """Target with level_updated_at includes it in level object."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 3,
                        "level": "5m_vwap",
                        "origin": "auto",
                        "status": "pending",
                        "level_updated_at": "2026-03-13T14:30:00+00:00",
                    },
                ]
            },
        }
        result = transform_target_fields(trade)
        level = result["targets"][0]["level"]
        assert level["name"] == "5m_vwap"
        assert level["updated_at"] == "2026-03-13T14:30:00+00:00"

    def test_target_level_updated_at_omitted_when_absent(self):
        """Target without level_updated_at omits it from level object."""
        trade = {
            "entry_price": Decimal("6000.00"),
            "direction": "long",
            "exit_settings": {
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 3,
                        "level": "D21EMA",
                        "origin": "auto",
                        "status": "pending",
                    },
                ]
            },
        }
        result = transform_target_fields(trade)
        level = result["targets"][0]["level"]
        assert level["name"] == "D21EMA"
        assert "updated_at" not in level


class TestPartialExitLevelTvid:
    """Tests for level_tvid in transform_partial_exit."""

    def test_level_tvid_included_when_present(self):
        """Partial exit with level_tvid includes it in output."""
        from uuid import uuid4

        exit_row = {
            "id": uuid4(),
            "trade_id": uuid4(),
            "exit_sequence": 1,
            "quantity": 3,
            "exit_price": Decimal("6020.00"),
            "exit_reason": "tp:fvg_supply_bottom",
            "pnl_points": Decimal("20.00"),
            "closed_at": datetime(2026, 3, 13, 14, 0, 0, tzinfo=pytz.UTC),
            "created_at": datetime(2026, 3, 13, 14, 0, 0, tzinfo=pytz.UTC),
            "level_tvid": "785975",
        }
        result = transform_partial_exit(exit_row)
        assert result["level_tvid"] == "785975"

    def test_level_tvid_omitted_when_absent(self):
        """Partial exit without level_tvid omits it from output."""
        from uuid import uuid4

        exit_row = {
            "id": uuid4(),
            "trade_id": uuid4(),
            "exit_sequence": 1,
            "quantity": 3,
            "exit_price": Decimal("6020.00"),
            "exit_reason": "tp:remainder",
            "pnl_points": Decimal("20.00"),
            "closed_at": datetime(2026, 3, 13, 14, 0, 0, tzinfo=pytz.UTC),
            "created_at": datetime(2026, 3, 13, 14, 0, 0, tzinfo=pytz.UTC),
        }
        result = transform_partial_exit(exit_row)
        assert "level_tvid" not in result


class TestTransformTargetFieldsTighteningReason:
    """Tests for stop.tightening_reason surfacing in transform_target_fields.
    The SL leg's keryx_orders.exit_reason joins in via the trades repo
    LATERAL as sl_exit_reason; only the three tightening triggers map to a
    UI label."""

    def _base_trade(self, sl_exit_reason: str | None) -> dict:
        return {
            "exit_settings": {"stop_loss": {"price": 5995.0}},
            "entry_price": 6000.0,
            "direction": "long",
            "sl_broker_aux_price": 5995.0,
            "sl_from_ibkr": False,
            "sl_exit_reason": sl_exit_reason,
        }

    def test_tighten_on_tp_passes_through(self):
        result = transform_target_fields(self._base_trade("tighten_on_tp"))
        assert result["stop"]["tightening_reason"] == "tighten_on_tp"

    def test_tighten_on_in_profit_passes_through(self):
        result = transform_target_fields(self._base_trade("tighten_on_in_profit"))
        assert result["stop"]["tightening_reason"] == "tighten_on_in_profit"

    def test_stale_trade_be_passes_through(self):
        result = transform_target_fields(self._base_trade("stale_trade_be"))
        assert result["stop"]["tightening_reason"] == "stale_trade_be"

    def test_stop_loss_maps_to_none(self):
        result = transform_target_fields(self._base_trade("stop_loss"))
        assert result["stop"]["tightening_reason"] is None

    def test_null_sl_exit_reason_maps_to_none(self):
        result = transform_target_fields(self._base_trade(None))
        assert result["stop"]["tightening_reason"] is None

    def test_unknown_value_maps_to_none(self):
        # pre_on_be is a different stop-management trigger that is not
        # surfaced on the trade card. Any value outside the whitelist maps
        # to None.
        result = transform_target_fields(self._base_trade("pre_on_be"))
        assert result["stop"]["tightening_reason"] is None
