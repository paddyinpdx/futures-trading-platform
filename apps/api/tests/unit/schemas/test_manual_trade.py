"""
Unit tests for ManualTradeRequest schema validation.

Tests targets, stop loss validation, and field constraints.
"""

import pytest
from pydantic import ValidationError

from schemas.trading import ManualTradeRequest, TargetInput


class TestManualTradeRequestSchema:
    """Tests for ManualTradeRequest Pydantic validation."""

    def test_minimal_valid_request(self):
        """Minimal valid request: ticker, direction, price."""
        req = ManualTradeRequest(ticker="MES", direction="long", price=6000.0)
        assert req.ticker == "MES"
        assert req.direction == "long"
        assert req.price == 6000.0
        assert req.targets is None
        assert req.price_stop_loss is None

    def test_with_targets(self):
        """Request with tiered take profit targets."""
        req = ManualTradeRequest(
            ticker="MES",
            direction="long",
            price=6000.0,
            price_stop_loss=5950.0,
            targets=[
                TargetInput(points=30.0, quantity=1),
                TargetInput(points=50.0, quantity=2),
            ],
        )
        assert len(req.targets) == 2
        assert req.targets[0].points == 30.0
        assert req.targets[0].quantity == 1
        assert req.targets[1].points == 50.0
        assert req.targets[1].quantity == 2

    def test_target_with_level(self):
        """Target with explicit level name."""
        req = ManualTradeRequest(
            ticker="MES",
            direction="long",
            price=6000.0,
            price_stop_loss=5950.0,
            targets=[TargetInput(points=30.0, quantity=1, level="rvw_w")],
        )
        assert req.targets[0].level == "rvw_w"

    def test_target_defaults_level_to_custom(self):
        """Target without level defaults to 'custom'."""
        req = ManualTradeRequest(
            ticker="MES",
            direction="long",
            price=6000.0,
            price_stop_loss=5950.0,
            targets=[TargetInput(points=30.0, quantity=1)],
        )
        assert req.targets[0].level == "custom"

    def test_with_stop_loss(self):
        """Request with stop loss price."""
        req = ManualTradeRequest(
            ticker="MES",
            direction="long",
            price=6000.0,
            price_stop_loss=5950.0,
        )
        assert req.price_stop_loss == 5950.0

    def test_with_both_targets_and_stop(self):
        """Request with both targets and stop loss."""
        req = ManualTradeRequest(
            ticker="MES",
            direction="short",
            price=6000.0,
            targets=[TargetInput(points=40.0, quantity=1)],
            price_stop_loss=6050.0,
        )
        assert req.targets is not None
        assert req.price_stop_loss == 6050.0

    def test_long_stop_below_price(self):
        """Long stop loss must be below entry price."""
        req = ManualTradeRequest(
            ticker="MES", direction="long", price=6000.0, price_stop_loss=5950.0
        )
        assert req.price_stop_loss == 5950.0

    def test_long_stop_above_price_rejected(self):
        """Long stop loss above entry price is rejected."""
        with pytest.raises(ValidationError, match="stop_loss must be below"):
            ManualTradeRequest(ticker="MES", direction="long", price=6000.0, price_stop_loss=6050.0)

    def test_short_stop_above_price(self):
        """Short stop loss must be above entry price."""
        req = ManualTradeRequest(
            ticker="MES", direction="short", price=6000.0, price_stop_loss=6050.0
        )
        assert req.price_stop_loss == 6050.0

    def test_short_stop_below_price_rejected(self):
        """Short stop loss below entry price is rejected."""
        with pytest.raises(ValidationError, match="stop_loss must be above"):
            ManualTradeRequest(
                ticker="MES", direction="short", price=6000.0, price_stop_loss=5950.0
            )

    def test_invalid_ticker_rejected(self):
        """Invalid ticker is rejected."""
        with pytest.raises(ValidationError, match="Invalid ticker"):
            ManualTradeRequest(ticker="AAPL", direction="long", price=180.0)

    def test_invalid_direction_rejected(self):
        """Invalid direction is rejected."""
        with pytest.raises(ValidationError):
            ManualTradeRequest(ticker="MES", direction="sideways", price=6000.0)

    def test_missing_price_rejected(self):
        """Missing price is rejected."""
        with pytest.raises(ValidationError):
            ManualTradeRequest(ticker="MES", direction="long")

    def test_no_account_field(self):
        """Account field was removed — not accepted."""
        req = ManualTradeRequest(ticker="MES", direction="long", price=6000.0)
        assert not hasattr(req, "account")

    def test_order_type_defaults_to_limit(self):
        """order_type defaults to 'limit' when not specified."""
        req = ManualTradeRequest(ticker="MES", direction="long", price=6000.0)
        assert req.order_type == "limit"

    def test_order_type_market(self):
        """order_type 'market' is accepted."""
        req = ManualTradeRequest(ticker="MES", direction="long", price=6000.0, order_type="market")
        assert req.order_type == "market"

    def test_order_type_limit_explicit(self):
        """order_type 'limit' can be set explicitly."""
        req = ManualTradeRequest(ticker="MES", direction="short", price=6000.0, order_type="limit")
        assert req.order_type == "limit"

    def test_order_type_invalid_rejected(self):
        """Invalid order_type is rejected."""
        with pytest.raises(ValidationError):
            ManualTradeRequest(ticker="MES", direction="long", price=6000.0, order_type="stop")


class TestManualTradeRequestBracketInvariant:
    """Bracket invariant: if custom targets are provided, stop loss is required.

    The "nothing specified" case is allowed (profile supplies both). The
    "partial override (targets only, no stop)" case is rejected because
    profile stop would be silently dropped.
    """

    def test_targets_without_stop_is_rejected(self):
        with pytest.raises(ValidationError, match="price_stop_loss is required"):
            ManualTradeRequest(
                ticker="MES",
                direction="long",
                price=6000.0,
                targets=[TargetInput(points=30.0, quantity=1)],
            )

    def test_targets_with_stop_is_accepted(self):
        req = ManualTradeRequest(
            ticker="MES",
            direction="long",
            price=6000.0,
            targets=[TargetInput(points=30.0, quantity=1)],
            price_stop_loss=5950.0,
        )
        assert req.targets is not None
        assert req.price_stop_loss == 5950.0

    def test_stop_without_targets_is_accepted(self):
        """Stop-only override is fine — targets come from profile and get placeholder-padded downstream."""
        req = ManualTradeRequest(
            ticker="MES",
            direction="long",
            price=6000.0,
            price_stop_loss=5950.0,
        )
        assert req.price_stop_loss == 5950.0
        assert req.targets is None

    def test_no_exit_settings_is_accepted(self):
        """Nothing specified — profile supplies both TPs and stop."""
        req = ManualTradeRequest(ticker="MES", direction="long", price=6000.0)
        assert req.targets is None
        assert req.price_stop_loss is None
