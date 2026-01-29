"""
Stress tests for scale-out exit logic.

These tests try to break the implementation with edge cases:
- Malformed data
- Boundary conditions
- Race conditions / state issues
- Unusual configurations
"""

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required for scale_out tests")

from schemas.trading_profiles import ScaleOutSettings, ScaleOutTarget
from services.trading.trade_monitoring_service import TradeMonitoringService
from schemas.system_config import SystemConfig


@pytest.fixture
def monitoring_service():
    """Create TradeMonitoringService with minimal mocks."""
    config = SystemConfig(
        timezone="America/Los_Angeles",
        market_open="06:30",
        market_close="13:00",
    )
    return TradeMonitoringService(MagicMock(), config)


# =============================================================================
# Missing/Malformed Trade Data
# =============================================================================


class TestMissingTradeData:
    """Test behavior when trade dict is missing expected fields."""

    def test_missing_remaining_quantity_uses_quantity(self, monitoring_service):
        """If remaining_quantity missing, should fall back to quantity."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            # remaining_quantity missing
            # initial_quantity missing
        }
        current_price = 6010.0

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["quantity"] == 5

    def test_missing_initial_quantity_uses_quantity(self, monitoring_service):
        """If initial_quantity missing, should fall back to quantity."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            # initial_quantity missing
        }
        current_price = 6010.0

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1

    def test_missing_runner_breakeven_triggered(self, monitoring_service):
        """If runner_breakeven_triggered missing, should default to False."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            # runner_breakeven_triggered missing
        }
        current_price = 5990.0  # At stop loss

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert exits[0]["exit_reason"] == "stop_loss"  # Not runner_be_exit

    def test_direction_bullish_treated_as_long(self, monitoring_service):
        """Direction 'bullish' should be treated same as 'long'."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "bullish",  # Not "long"
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6010.0  # +10 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_1"

    def test_direction_bearish_treated_as_short(self, monitoring_service):
        """Direction 'bearish' should be treated same as 'short'."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "bearish",  # Not "short"
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 5990.0  # +10 pts profit for short

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_1"


# =============================================================================
# Boundary Conditions
# =============================================================================


class TestBoundaryConditions:
    """Test exact boundary conditions."""

    def test_exactly_one_tick_below_target(self, monitoring_service):
        """Price exactly 0.01 below target should NOT trigger."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6009.99  # Just below +10

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 0

    def test_exactly_at_target(self, monitoring_service):
        """Price exactly at target should trigger."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6010.00  # Exactly +10

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_1"

    def test_exactly_at_stop_loss(self, monitoring_service):
        """Price exactly at stop loss should trigger."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 5990.00  # Exactly -10

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"

    def test_exactly_at_runner_breakeven(self, monitoring_service):
        """With runner BE active, price exactly at entry should trigger."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 5,
            "remaining_quantity": 5,
            "initial_quantity": 10,
            "runner_breakeven_triggered": True,
        }
        current_price = 6000.00  # Exactly at entry

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "runner_be_exit"

    def test_remaining_equals_1(self, monitoring_service):
        """Single contract remaining should still work."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 1,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 5990.00  # Stop loss

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["quantity"] == 1


# =============================================================================
# Extreme Price Moves
# =============================================================================


class TestExtremePriceMoves:
    """Test behavior with extreme price movements."""

    def test_massive_gap_up_hits_all_targets(self, monitoring_service):
        """Price gaps way past all targets should hit all at once."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=3),
                ScaleOutTarget(points=20.0, quantity=3),
                ScaleOutTarget(points=30.0, quantity=2),
                ScaleOutTarget(points=40.0, quantity=2),
            ],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6100.00  # +100 pts - way past all targets

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 4
        total_qty = sum(e["quantity"] for e in exits)
        assert total_qty == 10

    def test_massive_gap_down_hits_stop(self, monitoring_service):
        """Price gaps way below stop should trigger full stop."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 5800.00  # -200 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"
        assert exits[0]["quantity"] == 10

    def test_zero_point_target_rejected_by_schema(self, monitoring_service):
        """Target at 0 points should be rejected by schema validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ScaleOutSettings(
                enabled=True,
                targets=[ScaleOutTarget(points=0.0, quantity=5)],  # Invalid: must be >= 1
                stop_loss_points=10.0,
            )


# =============================================================================
# Quantity Math Edge Cases
# =============================================================================


class TestQuantityMath:
    """Test quantity calculations in various scenarios."""

    def test_target_quantity_greater_than_remaining(self, monitoring_service):
        """When target qty > remaining, should only exit remaining."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=100)],  # Want 100 but only have 5
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 5,
            "remaining_quantity": 5,
            "initial_quantity": 5,
            "runner_breakeven_triggered": False,
        }
        current_price = 6010.00

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["quantity"] == 5  # Can only exit what we have

    def test_multiple_targets_exceed_total_quantity(self, monitoring_service):
        """Target quantities > trade quantity should cap at trade quantity."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=7),  # 7
                ScaleOutTarget(points=20.0, quantity=7),  # 14 total (but only have 10)
            ],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6025.00  # Past both targets

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        total_qty = sum(e["quantity"] for e in exits)
        assert total_qty == 10  # Can't exit more than we have

    def test_already_partially_closed(self, monitoring_service):
        """Trade that already has some contracts closed."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=3),
                ScaleOutTarget(points=20.0, quantity=3),
                ScaleOutTarget(points=30.0, quantity=4),
            ],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 7,  # 3 already closed (target 1)
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6025.00  # Past targets 2 and partially 3

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Should only trigger target_2 (since target_1 already done)
        # And we haven't hit target_3's price yet (need +30)
        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_2"


# =============================================================================
# Runner BE State Issues
# =============================================================================


class TestRunnerBEStateIssues:
    """Test runner breakeven state edge cases."""

    def test_runner_be_true_but_config_none(self, monitoring_service):
        """Runner BE triggered but config has no runner_breakeven_trigger."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            runner_breakeven_trigger=None,  # No trigger configured
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 5,
            "initial_quantity": 10,
            "runner_breakeven_triggered": True,  # Somehow triggered anyway
        }
        current_price = 6000.00  # At entry

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Should still respect the runner BE state
        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "runner_be_exit"

    def test_stop_loss_before_runner_be_triggered(self, monitoring_service):
        """Stop loss should use original stop before runner BE is triggered."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=20.0, quantity=5)],
            runner_breakeven_trigger=20.0,
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,  # Not yet triggered
        }
        current_price = 5990.00  # At -10 stop

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"
        assert exits[0]["quantity"] == 10


# =============================================================================
# Empty/Degenerate Configurations
# =============================================================================


class TestDegenerateConfigs:
    """Test with unusual or degenerate configurations."""

    def test_empty_targets_list(self, monitoring_service):
        """No targets configured - should only have stop loss."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[],  # No targets
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6100.00  # Way up, but no targets

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 0  # No targets to hit

    def test_very_tight_stop_loss(self, monitoring_service):
        """1 point stop loss - very tight."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=1.0,  # Very tight
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 5999.00  # Just -1 pt

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"

    def test_very_wide_stop_loss(self, monitoring_service):
        """100 point stop loss - very wide."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=100.0,  # Very wide
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 5950.00  # -50 pts (within wide stop)

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 0  # Not at stop yet


# =============================================================================
# Decimal Precision
# =============================================================================


class TestDecimalPrecision:
    """Test handling of decimal precision in prices."""

    def test_fractional_entry_price(self, monitoring_service):
        """Entry price with decimals should work correctly."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.25"),  # With decimals
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6010.25  # Exactly +10 from entry

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_1"

    def test_float_entry_price(self, monitoring_service):
        """Float entry price should also work."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": 6000.25,  # Float, not Decimal
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6010.25

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert len(exits) == 1


# =============================================================================
# Simultaneous Target and Stop
# =============================================================================


class TestSimultaneousExits:
    """Test when multiple exit conditions trigger at same price."""

    def test_negative_target_rejected_by_schema(self, monitoring_service):
        """Negative point targets should be rejected by schema validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ScaleOutSettings(
                enabled=True,
                targets=[ScaleOutTarget(points=-5.0, quantity=5)],  # Invalid: must be >= 1
                stop_loss_points=10.0,
            )

    def test_target_hit_before_stop_evaluated(self, monitoring_service):
        """When both target and stop could trigger, target takes priority on its quantity."""
        # Scenario: price drops -15 pts. Target 1 is at +5 (not hit).
        # Stop is at -10. Should only trigger stop.
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=5.0, quantity=5)],  # Need +5 pts
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "remaining_quantity": 10,
            "initial_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 5985.00  # -15 pts (way past stop)

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Should only trigger stop loss (target not hit)
        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"
        assert exits[0]["quantity"] == 10
