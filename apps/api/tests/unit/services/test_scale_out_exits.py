"""
Unit tests for scale-out exit logic.

Tests:
- Target hitting at correct price levels
- Runner breakeven trigger
- Stop loss with and without runner BE
- Multiple targets in sequence
- Edge cases (quantity math)
"""

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

# Skip if pydantic not installed
pydantic = pytest.importorskip("pydantic", reason="pydantic required for scale_out tests")

from schemas.trading_profiles import ScaleOutSettings, ScaleOutTarget
from services.trading.trade_monitoring_service import TradeMonitoringService
from schemas.system_config import SystemConfig


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def base_config():
    """Base trading configuration."""
    return SystemConfig(
        timezone="America/Los_Angeles",
        market_open="06:30",
        market_close="13:00",
    )


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    return MagicMock()


@pytest.fixture
def monitoring_service(mock_db_pool, base_config):
    """Create TradeMonitoringService for testing scale-out helper."""
    return TradeMonitoringService(mock_db_pool, base_config)


@pytest.fixture
def scale_out_settings_basic():
    """Basic scale-out: 5 @ +10, 5 @ +20, stop at -10."""
    return ScaleOutSettings(
        enabled=True,
        targets=[
            ScaleOutTarget(points=10.0, quantity=5),
            ScaleOutTarget(points=20.0, quantity=5),
        ],
        runner_breakeven_trigger=None,
        stop_loss_points=10.0,
    )


@pytest.fixture
def scale_out_settings_with_runner_be():
    """Scale-out with runner BE trigger: 5 @ +10, 5 @ +20, runner BE at +20."""
    return ScaleOutSettings(
        enabled=True,
        targets=[
            ScaleOutTarget(points=10.0, quantity=5),
            ScaleOutTarget(points=20.0, quantity=5),
        ],
        runner_breakeven_trigger=20.0,
        stop_loss_points=10.0,
    )


@pytest.fixture
def long_trade_10_contracts():
    """Long trade with 10 contracts, all remaining."""
    return {
        "id": uuid4(),
        "ticker": "MES1",
        "direction": "long",
        "entry_price": Decimal("6000.00"),
        "quantity": 10,
        "initial_quantity": 10,
        "remaining_quantity": 10,
        "runner_breakeven_triggered": False,
    }


# =============================================================================
# Tests: Target Hitting
# =============================================================================


class TestScaleOutTargetHitting:
    """Test that targets are hit at correct price levels."""

    def test_no_exit_before_first_target(
        self, monitoring_service, scale_out_settings_basic, long_trade_10_contracts
    ):
        """Price below first target should not trigger any exits."""
        trade = long_trade_10_contracts
        current_price = 6005.0  # +5 pts (need +10 for first target)

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 0

    def test_first_target_hit(
        self, monitoring_service, scale_out_settings_basic, long_trade_10_contracts
    ):
        """Price at first target should trigger first exit."""
        trade = long_trade_10_contracts
        current_price = 6010.0  # +10 pts = first target

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 1
        assert exits[0]["quantity"] == 5
        assert exits[0]["exit_reason"] == "target_1"
        assert exits[0]["exit_price"] == 6010.0
        assert exits[0]["trigger_runner_be"] is False

    def test_both_targets_hit_at_once(
        self, monitoring_service, scale_out_settings_basic, long_trade_10_contracts
    ):
        """Price at or beyond second target should trigger both exits."""
        trade = long_trade_10_contracts
        current_price = 6025.0  # +25 pts (beyond both targets)

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 2
        assert exits[0]["exit_reason"] == "target_1"
        assert exits[0]["quantity"] == 5
        assert exits[1]["exit_reason"] == "target_2"
        assert exits[1]["quantity"] == 5

    def test_second_target_after_first_closed(self, monitoring_service, scale_out_settings_basic):
        """After first target closed, second target should still trigger."""
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 5,  # First 5 already closed
            "runner_breakeven_triggered": False,
        }
        current_price = 6020.0  # +20 pts = second target

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_2"
        assert exits[0]["quantity"] == 5


# =============================================================================
# Tests: Runner Breakeven
# =============================================================================


class TestScaleOutRunnerBreakeven:
    """Test runner breakeven trigger functionality."""

    def test_runner_be_triggered_at_target(
        self, monitoring_service, scale_out_settings_with_runner_be, long_trade_10_contracts
    ):
        """Second target should trigger runner BE when configured."""
        trade = long_trade_10_contracts
        current_price = 6020.0  # +20 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_with_runner_be,
        )

        # Find the target_2 exit
        target_2_exit = next((e for e in exits if e["exit_reason"] == "target_2"), None)
        assert target_2_exit is not None
        assert target_2_exit["trigger_runner_be"] is True

    def test_first_target_does_not_trigger_runner_be(
        self, monitoring_service, scale_out_settings_with_runner_be, long_trade_10_contracts
    ):
        """First target should NOT trigger runner BE (only at +20)."""
        trade = long_trade_10_contracts
        current_price = 6010.0  # +10 pts = first target only

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_with_runner_be,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_1"
        assert exits[0]["trigger_runner_be"] is False


# =============================================================================
# Tests: Stop Loss
# =============================================================================


class TestScaleOutStopLoss:
    """Test stop loss functionality."""

    def test_stop_loss_triggers(
        self, monitoring_service, scale_out_settings_basic, long_trade_10_contracts
    ):
        """Price at stop loss should trigger full exit."""
        trade = long_trade_10_contracts
        current_price = 5990.0  # -10 pts = stop loss

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"
        assert exits[0]["quantity"] == 10  # All remaining

    def test_runner_be_exit_at_breakeven(self, monitoring_service, scale_out_settings_basic):
        """After runner BE triggered, stop at entry (0 pts) should exit."""
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 5,  # 5 runners left
            "runner_breakeven_triggered": True,  # BE active
        }
        current_price = 6000.0  # At entry = 0 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "runner_be_exit"
        assert exits[0]["quantity"] == 5

    def test_runner_be_no_exit_when_profitable(self, monitoring_service, scale_out_settings_basic):
        """After runner BE triggered, profitable price should not exit."""
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 5,
            "runner_breakeven_triggered": True,
        }
        current_price = 6010.0  # +10 pts (profitable)

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 0  # No exit, still holding runners


# =============================================================================
# Tests: Short Trades
# =============================================================================


class TestScaleOutShortTrades:
    """Test scale-out logic for short trades."""

    @pytest.fixture
    def short_trade_10_contracts(self):
        """Short trade with 10 contracts."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "short",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 10,
            "runner_breakeven_triggered": False,
        }

    def test_short_first_target_hit(
        self, monitoring_service, scale_out_settings_basic, short_trade_10_contracts
    ):
        """Short trade: price down +10 pts should hit first target."""
        trade = short_trade_10_contracts
        current_price = 5990.0  # Entry 6000 - 10 = +10 pts profit for short

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_1"
        assert exits[0]["quantity"] == 5

    def test_short_stop_loss(
        self, monitoring_service, scale_out_settings_basic, short_trade_10_contracts
    ):
        """Short trade: price up should trigger stop loss."""
        trade = short_trade_10_contracts
        current_price = 6010.0  # Entry 6000 + 10 = -10 pts (loss)

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"


# =============================================================================
# Tests: Edge Cases
# =============================================================================


class TestScaleOutEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_disabled_returns_empty(self, monitoring_service, long_trade_10_contracts):
        """Disabled scale-out should return empty list."""
        settings = ScaleOutSettings(enabled=False)
        trade = long_trade_10_contracts
        current_price = 6100.0  # Way above targets

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        assert exits == []

    def test_zero_remaining_returns_empty(self, monitoring_service, scale_out_settings_basic):
        """Trade with zero remaining should return empty."""
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 0,  # All closed
            "runner_breakeven_triggered": False,
        }
        current_price = 6100.0

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert exits == []

    def test_partial_quantity_remaining(self, monitoring_service):
        """When remaining < target quantity, exit only what's remaining."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 3,  # Only 3 contracts total
            "initial_quantity": 3,
            "remaining_quantity": 3,
            "runner_breakeven_triggered": False,
        }
        current_price = 6010.0  # +10 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Should only exit 3 (all remaining), not 5 (target quantity)
        assert len(exits) == 1
        assert exits[0]["quantity"] == 3

    def test_runner_be_after_all_targets_hit(self, monitoring_service):
        """After all targets hit, runner should exit at breakeven (0 P&L)."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
                ScaleOutTarget(points=20.0, quantity=3),
            ],
            runner_breakeven_trigger=20.0,  # Triggers after target_2
            stop_loss_points=10.0,
        )
        # Trade already had targets hit, 2 remaining runners
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 2,  # Runner quantity
            "runner_breakeven_triggered": True,  # BE was triggered at target_2
        }
        # Price returned to entry (breakeven)
        current_price = 6000.0

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Should exit runners at breakeven
        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "runner_be_exit"
        assert exits[0]["quantity"] == 2

    def test_multiple_targets_hit_simultaneously(self, monitoring_service):
        """Price jumping past multiple targets should close all applicable."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=5.0, quantity=2),
                ScaleOutTarget(points=10.0, quantity=2),
                ScaleOutTarget(points=15.0, quantity=2),
            ],
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        # Price gaps up past all 3 targets
        current_price = 6020.0  # +20 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Should exit all 3 targets
        assert len(exits) == 3
        assert exits[0]["exit_reason"] == "target_1"
        assert exits[1]["exit_reason"] == "target_2"
        assert exits[2]["exit_reason"] == "target_3"
        assert sum(e["quantity"] for e in exits) == 6  # 2+2+2

    def test_stop_loss_after_partial_targets(self, monitoring_service):
        """Stop loss after some targets hit should close remaining."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
                ScaleOutTarget(points=20.0, quantity=3),
            ],
            stop_loss_points=5.0,
        )
        # Trade had first target hit, 5 remaining
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 5,  # 5 left after target_1
            "runner_breakeven_triggered": False,
        }
        # Price drops to stop loss
        current_price = 5995.0  # -5 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Should exit all remaining at stop loss
        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"
        assert exits[0]["quantity"] == 5

    def test_runner_be_not_triggered_below_threshold(self, monitoring_service):
        """Runner BE should not trigger if target didn't reach threshold."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
                ScaleOutTarget(points=20.0, quantity=3),
            ],
            runner_breakeven_trigger=25.0,  # Higher than target_2
            stop_loss_points=10.0,
        )
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 10,
            "runner_breakeven_triggered": False,
        }
        current_price = 6020.0  # +20 pts (hits target_2 but not BE trigger)

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Both targets hit, but runner BE should NOT be triggered
        for exit in exits:
            assert exit.get("trigger_runner_be", False) is False
