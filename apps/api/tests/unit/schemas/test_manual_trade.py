"""
Unit tests for ManualTradeRequest schema validation.

Tests scale_out_targets, stop loss validation, and field constraints.
"""

import pytest
from pydantic import ValidationError

from schemas.trading import ManualTradeRequest, ScaleOutTargetInput


class TestManualTradeRequestSchema:
    """Tests for ManualTradeRequest Pydantic validation."""

    def test_minimal_valid_request(self):
        """Minimal valid request: ticker, direction, price."""
        req = ManualTradeRequest(ticker="MES", direction="long", price=6000.0)
        assert req.ticker == "MES"
        assert req.direction == "long"
        assert req.price == 6000.0
        assert req.scale_out_targets is None
        assert req.price_stop_loss is None

    def test_with_scale_out_targets(self):
        """Request with tiered scale-out targets."""
        req = ManualTradeRequest(
            ticker="MES",
            direction="long",
            price=6000.0,
            scale_out_targets=[
                ScaleOutTargetInput(points=30.0, quantity=1),
                ScaleOutTargetInput(points=50.0, quantity=2),
            ],
        )
        assert len(req.scale_out_targets) == 2
        assert req.scale_out_targets[0].points == 30.0
        assert req.scale_out_targets[0].quantity == 1
        assert req.scale_out_targets[1].points == 50.0
        assert req.scale_out_targets[1].quantity == 2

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
        """Request with both scale-out targets and stop loss."""
        req = ManualTradeRequest(
            ticker="MES",
            direction="short",
            price=6000.0,
            scale_out_targets=[ScaleOutTargetInput(points=40.0, quantity=1)],
            price_stop_loss=6050.0,
        )
        assert req.scale_out_targets is not None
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

    def test_account_optional(self):
        """Account field is optional."""
        req = ManualTradeRequest(ticker="MES", direction="long", price=6000.0, account="IBKR-Paper")
        assert req.account == "IBKR-Paper"
