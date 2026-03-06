"""
Integration tests for scale-out target consumption.

Verifies that after a scale-out partial exit fires, the target is properly
consumed in exit_settings so it doesn't re-trigger on the next price tick.

Uses real DB (testcontainers) to test the full flow:
monitoring → partial_close → consume_target → re-check.
"""

import json
from datetime import datetime
from uuid import UUID

import pytest

from constants.market import PT_TZ
from context import TimeContext
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_monitoring_service import TradeMonitoringService
from tests.unit.conftest import insert_test_trade

PT = PT_TZ


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """Skip trade log writes during tests."""
    enable_skip_mode()
    yield
    disable_skip_mode()


def _make_system_config() -> SystemConfig:
    return SystemConfig.model_validate(
        {
            "timezone": "US/Pacific",
            "market_open": "06:30",
            "market_close": "13:00",
            "live_trading": False,
        }
    )


def _make_time_context(hour: int = 10, minute: int = 0, ticker: str = "MES") -> TimeContext:
    return TimeContext(
        ticker=ticker,
        current_time=datetime(2026, 3, 5, hour, minute, tzinfo=PT),
    )


# =============================================================================
# Manual scale-out target consumption
# =============================================================================


class TestManualScaleOutConsumption:
    """Manual targets must be consumed after firing to prevent re-trigger."""

    @pytest.mark.asyncio
    async def test_manual_target_fires_once_then_consumed(self, db):
        """A manual target fires on tick 1, is consumed, does NOT fire on tick 2."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 30.0, "quantity": 3, "manual": True},
                    ],
                },
            }
        )
        trade_id = await insert_test_trade(
            db,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Tick 1: price above target (25000 + 30 = 25030), should trigger
        result = await svc.check_exits("MES", 25035.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].quantity == 3
        assert result.scale_out_exits[0].exit_reason == "scale_out_tp"

        # Simulate what trade_service does: update remaining_qty and consume target
        from repositories.trades import TradeRepository

        repo = TradeRepository(db)
        await repo.update_remaining_quantity(UUID(trade_id), 9)
        await repo.consume_take_profit_target(UUID(trade_id), "scale_out_tp", 3)

        # Verify the target was removed from exit_settings
        trade = await db.fetchrow("SELECT exit_settings FROM trades WHERE id = $1", UUID(trade_id))
        es = json.loads(trade["exit_settings"])
        # Target fully consumed → removed entirely
        assert "scale_out" not in es or not es.get("scale_out", {}).get("targets")

        # Tick 2: same price, should NOT re-trigger
        result2 = await svc.check_exits("MES", 25035.0, time_context=tc)
        assert len(result2.scale_out_exits) == 0

    @pytest.mark.asyncio
    async def test_two_manual_targets_fire_independently(self, db):
        """First target fires and is consumed, second remains until its price is hit."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 30.0, "quantity": 3, "manual": True},
                        {"points": 60.0, "quantity": 6, "manual": True},
                    ],
                },
            }
        )
        trade_id = await insert_test_trade(
            db,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Tick 1: price hits first target only (30 pts, not 60)
        result = await svc.check_exits("MES", 25035.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].quantity == 3

        # Consume first target
        from repositories.trades import TradeRepository

        repo = TradeRepository(db)
        await repo.update_remaining_quantity(UUID(trade_id), 9)
        await repo.consume_take_profit_target(UUID(trade_id), "scale_out_tp", 3)

        # Verify first target removed, second remains
        trade = await db.fetchrow("SELECT exit_settings FROM trades WHERE id = $1", UUID(trade_id))
        es = json.loads(trade["exit_settings"])
        remaining_targets = es["scale_out"]["targets"]
        assert len(remaining_targets) == 1
        assert remaining_targets[0]["points"] == 60.0

        # Tick 2: same price, first target doesn't re-fire
        result2 = await svc.check_exits("MES", 25035.0, time_context=tc)
        assert len(result2.scale_out_exits) == 0

        # Tick 3: price hits second target (60 pts from 25000)
        result3 = await svc.check_exits("MES", 25065.0, time_context=tc)
        assert len(result3.scale_out_exits) == 1
        assert result3.scale_out_exits[0].quantity == 6

    @pytest.mark.asyncio
    async def test_partial_consumption_tracks_filled(self, db):
        """A target with quantity > closed_quantity gets partially consumed."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 30.0, "quantity": 6, "manual": True},
                    ],
                },
            }
        )
        trade_id = await insert_test_trade(
            db,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        from repositories.trades import TradeRepository

        repo = TradeRepository(db)

        # Consume 3 of 6
        await repo.consume_take_profit_target(UUID(trade_id), "scale_out_tp", 3)

        trade = await db.fetchrow("SELECT exit_settings FROM trades WHERE id = $1", UUID(trade_id))
        es = json.loads(trade["exit_settings"])
        target = es["scale_out"]["targets"][0]
        assert target["filled"] == 3
        assert target["quantity"] == 6

        # Consume remaining 3 → target fully removed
        await repo.consume_take_profit_target(UUID(trade_id), "scale_out_tp", 3)

        trade = await db.fetchrow("SELECT exit_settings FROM trades WHERE id = $1", UUID(trade_id))
        es = json.loads(trade["exit_settings"])
        assert "scale_out" not in es or not es.get("scale_out", {}).get("targets")


# =============================================================================
# Key Level TP consumption (regression — existing behavior preserved)
# =============================================================================


class TestKeyLevelTPConsumption:
    """KL TP target is cleared after firing (existing behavior, now via unified method)."""

    @pytest.mark.asyncio
    async def test_kl_tp_cleared_after_consumption(self, db):
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "take_profit": {
                    "key_level": {
                        "target_points": 20.0,
                        "quantity": 3,
                        "level_name": "D21EMA",
                        "target_price": 6020.0,
                    }
                },
            }
        )
        trade_id = await insert_test_trade(
            db,
            entry_price=6000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        from repositories.trades import TradeRepository

        repo = TradeRepository(db)
        await repo.consume_take_profit_target(UUID(trade_id), "key_level_tp:D21EMA", 3)

        trade = await db.fetchrow("SELECT exit_settings FROM trades WHERE id = $1", UUID(trade_id))
        es = json.loads(trade["exit_settings"])
        assert "key_level" not in es.get("take_profit", {})


# =============================================================================
# Remainder TP (no consumption needed — regression)
# =============================================================================


class TestRemainderTPConsumption:
    """Remainder TP consumption is a no-op (it closes all remaining)."""

    @pytest.mark.asyncio
    async def test_remainder_tp_does_not_modify_exit_settings(self, db):
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "take_profit": {"remainder": {"enabled": True, "points": 60.0}},
            }
        )
        trade_id = await insert_test_trade(
            db,
            entry_price=6000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        from repositories.trades import TradeRepository

        repo = TradeRepository(db)
        await repo.consume_take_profit_target(UUID(trade_id), "remainder_tp", 12)

        # exit_settings unchanged
        trade = await db.fetchrow("SELECT exit_settings FROM trades WHERE id = $1", UUID(trade_id))
        es = json.loads(trade["exit_settings"])
        assert es["take_profit"]["remainder"]["enabled"] is True


# =============================================================================
# Unified monitoring: targets don't re-fire after consumption
# =============================================================================


class TestUnifiedMonitoringNoRetrigger:
    """End-to-end: monitoring + consumption prevents re-trigger across sources."""

    @pytest.mark.asyncio
    async def test_kl_tp_does_not_retrigger_after_filled(self, db):
        """KL TP with quantity 3: fires once, then consumption guard prevents re-fire."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "take_profit": {
                    "key_level": {
                        "target_points": 20.0,
                        "quantity": 3,
                        "level_name": "D21EMA",
                        "target_price": 6020.0,
                    }
                },
            }
        )
        trade_id = await insert_test_trade(
            db,
            entry_price=6000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Tick 1: triggers KL TP
        result = await svc.check_exits("MES", 6025.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].exit_reason == "key_level_tp:D21EMA"

        # Simulate consumption
        from repositories.trades import TradeRepository

        repo = TradeRepository(db)
        await repo.update_remaining_quantity(UUID(trade_id), 9)
        await repo.consume_take_profit_target(UUID(trade_id), "key_level_tp:D21EMA", 3)

        # Tick 2: same price, should NOT re-trigger
        result2 = await svc.check_exits("MES", 6025.0, time_context=tc)
        assert len(result2.scale_out_exits) == 0

    @pytest.mark.asyncio
    async def test_mixed_kl_and_manual_targets(self, db):
        """KL TP + manual targets: each fires independently at its own level."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "take_profit": {
                    "key_level": {
                        "target_points": 20.0,
                        "quantity": 3,
                        "level_name": "POC",
                        "target_price": 6020.0,
                    }
                },
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 40.0, "quantity": 3, "manual": True},
                    ],
                },
            }
        )
        trade_id = await insert_test_trade(
            db,
            entry_price=6000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Tick 1: price at 6025 — KL TP triggers (20 pts), manual doesn't (40 pts)
        result = await svc.check_exits("MES", 6025.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].exit_reason == "key_level_tp:POC"

        # Consume KL TP
        from repositories.trades import TradeRepository

        repo = TradeRepository(db)
        await repo.update_remaining_quantity(UUID(trade_id), 9)
        await repo.consume_take_profit_target(UUID(trade_id), "key_level_tp:POC", 3)

        # Tick 2: price at 6045 — manual target triggers (40 pts)
        result2 = await svc.check_exits("MES", 6045.0, time_context=tc)
        assert len(result2.scale_out_exits) == 1
        assert result2.scale_out_exits[0].exit_reason == "scale_out_tp"
        assert result2.scale_out_exits[0].quantity == 3


# =============================================================================
# Edge cases
# =============================================================================


class TestEdgeCases:
    """Edge cases and boundary conditions."""

    @pytest.mark.asyncio
    async def test_short_direction_manual_target(self, db):
        """Manual targets work for short trades (price must fall below entry)."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 30.0, "quantity": 3, "manual": True},
                    ],
                },
            }
        )
        await insert_test_trade(
            db,
            direction="short",
            entry_price=25000.0,
            quantity=6,
            initial_quantity=6,
            remaining_quantity=6,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Price above entry — should NOT trigger for shorts
        result = await svc.check_exits("MES", 25010.0, time_context=tc)
        assert len(result.scale_out_exits) == 0

        # Price below entry by 30+ pts — should trigger
        result2 = await svc.check_exits("MES", 24965.0, time_context=tc)
        assert len(result2.scale_out_exits) == 1
        assert result2.scale_out_exits[0].quantity == 3

    @pytest.mark.asyncio
    async def test_both_targets_fire_on_same_tick(self, db):
        """When price exceeds BOTH targets, both fire in one monitoring pass."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 20.0, "quantity": 3, "manual": True},
                        {"points": 30.0, "quantity": 3, "manual": True},
                    ],
                },
            }
        )
        await insert_test_trade(
            db,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Price exceeds both targets (25000 + 20 and + 30)
        result = await svc.check_exits("MES", 25040.0, time_context=tc)
        assert len(result.scale_out_exits) == 2
        assert result.scale_out_exits[0].quantity == 3
        assert result.scale_out_exits[1].quantity == 3

    @pytest.mark.asyncio
    async def test_target_quantity_capped_at_remaining(self, db):
        """If target wants 6 contracts but only 3 remain, caps at 3."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 20.0, "quantity": 6, "manual": True},
                    ],
                },
            }
        )
        await insert_test_trade(
            db,
            entry_price=25000.0,
            quantity=6,
            initial_quantity=6,
            remaining_quantity=3,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        result = await svc.check_exits("MES", 25025.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].quantity == 3  # Capped at remaining

    @pytest.mark.asyncio
    async def test_no_targets_when_remaining_is_zero(self, db):
        """No scale-outs when remaining_quantity is 0."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 20.0, "quantity": 3, "manual": True},
                    ],
                },
            }
        )
        await insert_test_trade(
            db,
            entry_price=25000.0,
            quantity=6,
            initial_quantity=6,
            remaining_quantity=0,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        result = await svc.check_exits("MES", 25025.0, time_context=tc)
        assert len(result.scale_out_exits) == 0

    @pytest.mark.asyncio
    async def test_remainder_tp_closes_all_remaining(self, db):
        """Remainder TP with quantity=0 closes all remaining contracts."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "take_profit": {"remainder": {"enabled": True, "points": 40.0}},
            }
        )
        await insert_test_trade(
            db,
            entry_price=6000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=9,  # Some already exited
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        result = await svc.check_exits("MES", 6045.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].quantity == 9  # All remaining
        assert result.scale_out_exits[0].exit_reason == "remainder_tp"

    @pytest.mark.asyncio
    async def test_already_partially_filled_target_in_jsonb(self, db):
        """A target with filled=2 of quantity=6 only fires for the unfilled 4."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 20.0, "quantity": 6, "manual": True, "filled": 2},
                    ],
                },
            }
        )
        await insert_test_trade(
            db,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=10,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        result = await svc.check_exits("MES", 25025.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].quantity == 4  # 6 - 2 = 4 unfilled

    @pytest.mark.asyncio
    async def test_fully_filled_target_skipped(self, db):
        """A target with filled == quantity is skipped entirely."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 20.0, "quantity": 3, "manual": True, "filled": 3},
                        {"points": 40.0, "quantity": 3, "manual": True},
                    ],
                },
            }
        )
        await insert_test_trade(
            db,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=9,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Price exceeds both targets, but first is fully filled
        result = await svc.check_exits("MES", 25045.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].exit_reason == "scale_out_tp"
        # Should be the second target (40 pts), not the first

    @pytest.mark.asyncio
    async def test_exact_reproduction_of_bug(self, db):
        """
        Reproduce the exact bug scenario: 12 contracts, 2 manual targets,
        price past first target. Should fire only once per tick, and after
        consumption, should not re-fire.
        """
        # Exactly as the user set: 3c at ~62 pts, 6c at ~405 pts
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 13.0},
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 62.01, "quantity": 3, "manual": True},
                        {"points": 405.0, "quantity": 6, "manual": True},
                    ],
                },
            }
        )
        trade_id = await insert_test_trade(
            db,
            ticker="MNQ",
            entry_price=25027.58,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context(ticker="MNQ")

        # Tick 1: price at 25090 (62.42 pts above entry) — first target triggers
        result = await svc.check_exits("MNQ", 25090.0, time_context=tc)
        assert len(result.scale_out_exits) == 1
        assert result.scale_out_exits[0].quantity == 3
        assert result.scale_out_exits[0].exit_reason == "scale_out_tp"

        # Consume and update remaining
        from repositories.trades import TradeRepository

        repo = TradeRepository(db)
        await repo.update_remaining_quantity(UUID(trade_id), 9)
        await repo.consume_take_profit_target(UUID(trade_id), "scale_out_tp", 3)

        # Tick 2: same price — first target consumed, second not reached
        result2 = await svc.check_exits("MNQ", 25090.0, time_context=tc)
        assert len(result2.scale_out_exits) == 0

        # Tick 3: still same price — still no re-trigger
        result3 = await svc.check_exits("MNQ", 25090.0, time_context=tc)
        assert len(result3.scale_out_exits) == 0

        # Tick 4: price hits second target (405 pts from entry = 25432.58)
        result4 = await svc.check_exits("MNQ", 25435.0, time_context=tc)
        assert len(result4.scale_out_exits) == 1
        assert result4.scale_out_exits[0].quantity == 6
