"""
Unit tests for scale-out exit logic.

Tests:
- Target hitting at correct price levels
- Tighter stop trigger (moves stop closer when triggered)
- Multiple targets in sequence
- Edge cases (quantity math)

NOTE: Stop loss is now handled separately at the exit_settings level,
not through scale_out. Scale_out is purely for profit targets.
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
    """Basic scale-out: 5 @ +10, 5 @ +20 (no tighter stop)."""
    return ScaleOutSettings(
        enabled=True,
        targets=[
            ScaleOutTarget(points=10.0, quantity=5),
            ScaleOutTarget(points=20.0, quantity=5),
        ],
        tighter_stop_trigger=None,
    )


@pytest.fixture
def scale_out_settings_with_tighter_stop():
    """Scale-out with tighter stop trigger: 5 @ +10, 5 @ +20, tighter stop at +20."""
    return ScaleOutSettings(
        enabled=True,
        targets=[
            ScaleOutTarget(points=10.0, quantity=5),
            ScaleOutTarget(points=20.0, quantity=5),
        ],
        tighter_stop_trigger=20.0,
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
        "tighter_stop_triggered": False,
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
            "tighter_stop_triggered": False,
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
# Tests: Tighter Stop
# =============================================================================


class TestScaleOutTighterStop:
    """Test tighter stop trigger functionality."""

    def test_tighter_stop_exit_at_entry(
        self, monitoring_service, scale_out_settings_with_tighter_stop
    ):
        """After tighter stop triggered, price at entry should trigger tighter_stop exit."""
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 5,  # 5 runners left
            "tighter_stop_triggered": True,  # Tighter stop active
        }
        current_price = 6000.0  # At entry = 0 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_with_tighter_stop,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "tighter_stop"
        assert exits[0]["quantity"] == 5

    def test_first_target_does_not_trigger_tighter_stop(
        self, monitoring_service, scale_out_settings_with_tighter_stop, long_trade_10_contracts
    ):
        """First target should NOT trigger tighter stop (only at +20)."""
        trade = long_trade_10_contracts
        current_price = 6010.0  # +10 pts = first target only

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_with_tighter_stop,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "target_1"


# =============================================================================
# Tests: Tighter Stop Exit
# =============================================================================


class TestTighterStopExit:
    """Test tighter stop exit functionality."""

    def test_tighter_stop_exit_at_breakeven(self, monitoring_service, scale_out_settings_basic):
        """After tighter stop triggered, stop at entry (0 pts) should exit."""
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 5,  # 5 runners left
            "tighter_stop_triggered": True,  # Tighter stop active
        }
        current_price = 6000.0  # At entry = 0 pts

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=scale_out_settings_basic,
        )

        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "tighter_stop"
        assert exits[0]["quantity"] == 5

    def test_tighter_stop_no_exit_when_profitable(
        self, monitoring_service, scale_out_settings_basic
    ):
        """After tighter stop triggered, profitable price should not exit."""
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 5,
            "tighter_stop_triggered": True,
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
            "tighter_stop_triggered": False,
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
            "tighter_stop_triggered": False,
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
            "tighter_stop_triggered": False,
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

    def test_tighter_stop_after_all_targets_hit(self, monitoring_service):
        """After all targets hit, remaining should exit at tighter stop (0 P&L)."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
                ScaleOutTarget(points=20.0, quantity=3),
            ],
            tighter_stop_trigger=20.0,  # Triggers after target_2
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
            "tighter_stop_triggered": True,  # Tighter stop was triggered at target_2
        }
        # Price returned to entry (breakeven)
        current_price = 6000.0

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Should exit runners at tighter stop
        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "tighter_stop"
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
            "tighter_stop_triggered": False,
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

    def test_tighter_stop_not_triggered_below_threshold(self, monitoring_service):
        """Tighter stop should not trigger if profit didn't reach threshold."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
                ScaleOutTarget(points=20.0, quantity=3),
            ],
            tighter_stop_trigger=25.0,  # Higher than target_2
        )
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 10,
            "tighter_stop_triggered": False,
        }
        current_price = 6020.0  # +20 pts (hits target_2 but not tighter stop trigger)

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        # Both targets hit, but no tighter_stop exit (not triggered yet)
        for exit_action in exits:
            assert exit_action["exit_reason"] != "tighter_stop"


# =============================================================================
# Tests: Over-Exit Guard
# =============================================================================


class TestScaleOutOverExitGuard:
    """Test that total exit quantity never exceeds remaining quantity."""

    def test_exits_capped_when_exceeding_remaining(self, monitoring_service):
        """When stale remaining_quantity is less than target totals, cap exits."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
                ScaleOutTarget(points=20.0, quantity=5),
            ],
        )
        # Trade has remaining_quantity=3 but targets sum to 10
        # This simulates a stale remaining_quantity scenario
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 3,  # Stale: should be less than target total
            "tighter_stop_triggered": False,
        }
        current_price = 6025.0  # Past both targets

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        total_exit_qty = sum(e["quantity"] for e in exits)
        assert total_exit_qty <= 3, f"Total exits ({total_exit_qty}) must not exceed remaining (3)"

    def test_exits_never_exceed_remaining_after_partial_close(self, monitoring_service):
        """After partial close, scale-out exits respect remaining quantity."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=5.0, quantity=3),
                ScaleOutTarget(points=10.0, quantity=3),
                ScaleOutTarget(points=15.0, quantity=3),
            ],
        )
        # Trade originally had 10 contracts, 6 already closed, 4 remaining
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 4,
            "tighter_stop_triggered": False,
        }
        current_price = 6020.0  # Past all three targets

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        total_exit_qty = sum(e["quantity"] for e in exits)
        assert total_exit_qty <= 4, f"Total exits ({total_exit_qty}) must not exceed remaining (4)"

    def test_tighter_stop_exit_respects_remaining(self, monitoring_service):
        """Tighter stop exit combined with targets doesn't exceed remaining."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
            ],
            tighter_stop_trigger=10.0,
        )
        # remaining_quantity is 2, but target wants to close 5
        # plus tighter stop would want to close remaining
        trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "quantity": 10,
            "initial_quantity": 10,
            "remaining_quantity": 2,
            "tighter_stop_triggered": True,
        }
        # At entry = 0 pts, should trigger tighter_stop exit
        current_price = 6000.0

        exits = monitoring_service._check_scale_out_exits(
            trade=trade,
            current_price=current_price,
            scale_out_settings=settings,
        )

        total_exit_qty = sum(e["quantity"] for e in exits)
        assert total_exit_qty <= 2, f"Total exits ({total_exit_qty}) must not exceed remaining (2)"
