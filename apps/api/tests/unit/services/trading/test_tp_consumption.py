"""
Integration tests for unified take-profit target consumption.

Verifies that after a take-profit target fires, it is properly marked as
"filled" in exit_settings.targets[] so it doesn't re-trigger on the next tick.

Uses real DB (testcontainers) to test the full flow:
monitoring → mark_target_filled → re-check.
"""

import json
from datetime import datetime
from uuid import UUID

import pytest

from constants.market import PT_TZ
from context import TimeContext
from repositories.trades import TradeRepository
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_monitoring_service import TradeMonitoringService
from tests.unit.conftest import (
    insert_backtest_run,
    insert_test_trade as _insert_test_trade_raw,
)

PT = PT_TZ


async def insert_test_trade(db, **kwargs):
    """Backtest-scoped wrapper around the shared helper.

    This whole file tests Keryx-side TP consumption logic — the
    price-tick TP loop in evaluate_trade that ONLY runs in backtest
    mode (live trades let IBKR's bracket TP child handle it; see the
    keryx_tp_check_blocked gate in _exit_orchestration.py). Default
    ``backtest_run_id`` to a freshly-inserted backtest run so every
    trade is correctly scoped as backtest and the FK to backtest_runs
    is satisfied. Tests that want to scope all trades to a shared run
    (so ``check_exits(backtest_run_id=...)`` finds them) should pass
    ``backtest_run_id=bt_run`` explicitly.
    """
    if "backtest_run_id" not in kwargs:
        run_id = await insert_backtest_run(db)
        kwargs["backtest_run_id"] = UUID(run_id)
    return await _insert_test_trade_raw(db, **kwargs)


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """Skip trade log writes during tests."""
    enable_skip_mode()
    yield
    disable_skip_mode()


@pytest.fixture
async def bt_run(db):
    """A single backtest_runs row for the test's lifetime.

    All trades inserted by this file's ``insert_test_trade`` wrapper are
    scoped to this run; tests must also pass ``backtest_run_id=bt_run``
    to ``svc.check_exits()`` so the price-tick TP loop (gated on
    backtest mode by the 2026-05-19 phantom-exit fix) sees them.
    """
    return UUID(await insert_backtest_run(db))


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


def _unified_exit_settings(*targets, stop_initial: float = 50.0) -> str:
    """Build exit_settings JSON with unified targets[] and a stop loss."""
    return json.dumps(
        {
            "stop_loss": {"initial": stop_initial},
            "targets": list(targets),
        }
    )


def _target(points: float, quantity: int, level: str = "custom", origin: str = "manual") -> dict:
    """Shorthand for a pending target dict."""
    return {
        "points": points,
        "quantity": quantity,
        "level": level,
        "origin": origin,
        "status": "pending",
    }


# =============================================================================
# mark_target_filled — unit tests (matches by points + level)
# =============================================================================


class TestMarkTargetFilled:
    """mark_target_filled marks the correct target by points + level match."""

    @pytest.mark.asyncio
    async def test_marks_target_by_points_and_level(self, db):
        exit_settings = _unified_exit_settings(
            _target(30.0, 3, "custom"),
            _target(60.0, 6, "D21EMA", "auto"),
        )
        trade_id = await insert_test_trade(
            db, entry_price=25000.0, quantity=12, exit_settings=exit_settings
        )

        repo = TradeRepository(db)
        await repo.mark_target_filled(UUID(trade_id), 30.0, "custom")

        trade = await db.fetchrow(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
        es = json.loads(trade["exit_settings"])
        assert es["targets"][0]["status"] == "filled"
        assert es["targets"][1]["status"] == "pending"

    @pytest.mark.asyncio
    async def test_out_of_order_targets_marks_correct_one(self, db):
        """The original bug: higher-points target at index 0, lower at index 1.
        Lower fires — lower must be marked, not index 0."""
        exit_settings = _unified_exit_settings(
            _target(120.0, 3, "D21EMA", "auto"),
            _target(40.0, 3, "custom"),
        )
        trade_id = await insert_test_trade(
            db, entry_price=25000.0, quantity=12, exit_settings=exit_settings
        )

        repo = TradeRepository(db)
        await repo.mark_target_filled(UUID(trade_id), 40.0, "custom")

        trade = await db.fetchrow(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
        es = json.loads(trade["exit_settings"])
        assert es["targets"][0]["status"] == "pending"  # 120.0 untouched
        assert es["targets"][1]["status"] == "filled"  # 40.0 marked

    @pytest.mark.asyncio
    async def test_same_points_different_levels(self, db):
        """Two targets at same points but different levels — marks the right one."""
        exit_settings = _unified_exit_settings(
            _target(50.0, 3, "custom"),
            _target(50.0, 3, "D21EMA", "auto"),
        )
        trade_id = await insert_test_trade(
            db, entry_price=25000.0, quantity=12, exit_settings=exit_settings
        )

        repo = TradeRepository(db)
        await repo.mark_target_filled(UUID(trade_id), 50.0, "D21EMA")

        trade = await db.fetchrow(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
        es = json.loads(trade["exit_settings"])
        assert es["targets"][0]["status"] == "pending"  # custom untouched
        assert es["targets"][1]["status"] == "filled"  # D21EMA marked

    @pytest.mark.asyncio
    async def test_already_filled_not_double_marked(self, db):
        """Already-filled target returns without mutating."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "targets": [
                    {
                        "points": 30.0,
                        "quantity": 3,
                        "level": "custom",
                        "origin": "manual",
                        "status": "filled",
                    },
                ],
            }
        )
        trade_id = await insert_test_trade(
            db, entry_price=25000.0, quantity=12, exit_settings=exit_settings
        )

        repo = TradeRepository(db)
        await repo.mark_target_filled(UUID(trade_id), 30.0, "custom")

        trade = await db.fetchrow(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
        es = json.loads(trade["exit_settings"])
        assert es["targets"][0]["status"] == "filled"

    @pytest.mark.asyncio
    async def test_remainder_target_gets_marked(self, db):
        """Remainder target (quantity=0) can be marked filled."""
        exit_settings = _unified_exit_settings(
            _target(100.0, 0, "remainder", "auto"),
        )
        trade_id = await insert_test_trade(
            db, entry_price=25000.0, quantity=12, exit_settings=exit_settings
        )

        repo = TradeRepository(db)
        await repo.mark_target_filled(UUID(trade_id), 100.0, "remainder")

        trade = await db.fetchrow(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
        es = json.loads(trade["exit_settings"])
        assert es["targets"][0]["status"] == "filled"


# =============================================================================
# Monitoring + consumption: targets fire once then are consumed
# =============================================================================


class TestMonitoringTargetConsumption:
    """End-to-end: check_exits finds targets, mark_target_filled prevents re-trigger."""

    @pytest.mark.asyncio
    async def test_single_target_fires_once_then_consumed(self, db, bt_run):
        """Target fires on tick 1, is consumed, does NOT fire on tick 2."""
        exit_settings = _unified_exit_settings(_target(30.0, 3))
        trade_id = await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Tick 1: price above target (25000 + 30 = 25030)
        result = await svc.check_exits("MES", 25035.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].quantity == 3
        assert result.partial_close_exits[0].exit_reason == "tp:custom"

        # Simulate consumption (fixture state — production path covered elsewhere)
        repo = TradeRepository(db)
        await db.execute(
            "UPDATE keryx_trades SET remaining_quantity = 9 WHERE id = $1", UUID(trade_id)
        )
        await repo.mark_target_filled(UUID(trade_id), 30.0, "custom")

        # Tick 2: same price, should NOT re-trigger
        result2 = await svc.check_exits("MES", 25035.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result2.partial_close_exits) == 0

    @pytest.mark.asyncio
    async def test_two_targets_fire_independently(self, db, bt_run):
        """First target fires and is consumed, second fires later at its price."""
        exit_settings = _unified_exit_settings(
            _target(30.0, 3),
            _target(60.0, 6),
        )
        trade_id = await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Tick 1: only first target fires
        result = await svc.check_exits("MES", 25035.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].quantity == 3

        # Consume first target (fixture state)
        repo = TradeRepository(db)
        await db.execute(
            "UPDATE keryx_trades SET remaining_quantity = 9 WHERE id = $1", UUID(trade_id)
        )
        await repo.mark_target_filled(UUID(trade_id), 30.0, "custom")

        # Tick 2: same price, first doesn't re-fire
        result2 = await svc.check_exits("MES", 25035.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result2.partial_close_exits) == 0

        # Tick 3: price hits second target
        result3 = await svc.check_exits("MES", 25065.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result3.partial_close_exits) == 1
        assert result3.partial_close_exits[0].quantity == 6

    @pytest.mark.asyncio
    async def test_both_targets_fire_on_same_tick(self, db, bt_run):
        """Price exceeds both targets — both fire in one monitoring pass."""
        exit_settings = _unified_exit_settings(
            _target(20.0, 3),
            _target(30.0, 3),
        )
        await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        result = await svc.check_exits("MES", 25040.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 2
        assert result.partial_close_exits[0].quantity == 3
        assert result.partial_close_exits[1].quantity == 3


# =============================================================================
# Mixed origins: KL TP + manual + remainder
# =============================================================================


class TestMixedOriginTargets:
    """KL TP, manual, and remainder targets coexist and fire independently."""

    @pytest.mark.asyncio
    async def test_kl_tp_fires_then_manual_fires(self, db, bt_run):
        """KL TP at 20 pts fires first, manual at 40 pts fires second."""
        exit_settings = _unified_exit_settings(
            _target(20.0, 3, "POC", "auto"),
            _target(40.0, 3, "custom"),
        )
        trade_id = await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=6000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Tick 1: KL TP triggers (20 pts), manual doesn't (40 pts)
        result = await svc.check_exits("MES", 6025.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].exit_reason == "tp:POC"

        # Consume KL TP (fixture state)
        repo = TradeRepository(db)
        await db.execute(
            "UPDATE keryx_trades SET remaining_quantity = 9 WHERE id = $1", UUID(trade_id)
        )
        await repo.mark_target_filled(UUID(trade_id), 20.0, "POC")

        # Tick 2: manual target triggers
        result2 = await svc.check_exits("MES", 6045.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result2.partial_close_exits) == 1
        assert result2.partial_close_exits[0].exit_reason == "tp:custom"
        assert result2.partial_close_exits[0].quantity == 3

    @pytest.mark.asyncio
    async def test_kl_manual_remainder_all_fire_sequentially(self, db, bt_run):
        """Three targets from different origins, each fires at its price."""
        exit_settings = _unified_exit_settings(
            _target(20.0, 3, "POC", "auto"),
            _target(40.0, 2, "custom"),
            _target(100.0, 0, "remainder", "auto"),
        )
        trade_id = await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=6000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()
        repo = TradeRepository(db)

        # KL TP fires
        result1 = await svc.check_exits("MES", 6025.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result1.partial_close_exits) == 1
        assert result1.partial_close_exits[0].exit_reason == "tp:POC"
        await db.execute(
            "UPDATE keryx_trades SET remaining_quantity = 9 WHERE id = $1", UUID(trade_id)
        )
        await repo.mark_target_filled(UUID(trade_id), 20.0, "POC")

        # Manual fires
        result2 = await svc.check_exits("MES", 6045.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result2.partial_close_exits) == 1
        assert result2.partial_close_exits[0].exit_reason == "tp:custom"
        assert result2.partial_close_exits[0].quantity == 2
        await db.execute(
            "UPDATE keryx_trades SET remaining_quantity = 7 WHERE id = $1", UUID(trade_id)
        )
        await repo.mark_target_filled(UUID(trade_id), 40.0, "custom")

        # Remainder fires (all remaining = 7)
        result3 = await svc.check_exits("MES", 6105.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result3.partial_close_exits) == 1
        assert result3.partial_close_exits[0].exit_reason == "tp:remainder"
        assert result3.partial_close_exits[0].quantity == 7

    @pytest.mark.asyncio
    async def test_remainder_only_fires_all_remaining(self, db, bt_run):
        """Trade with only a remainder target closes all remaining."""
        exit_settings = _unified_exit_settings(
            _target(40.0, 0, "remainder", "auto"),
        )
        await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=6000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=9,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        result = await svc.check_exits("MES", 6045.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].quantity == 9
        assert result.partial_close_exits[0].exit_reason == "tp:remainder"


# =============================================================================
# Edge cases
# =============================================================================


class TestEdgeCases:
    """Edge cases and boundary conditions."""

    @pytest.mark.asyncio
    async def test_short_direction_target(self, db, bt_run):
        """Targets fire for short trades when price falls below entry."""
        exit_settings = _unified_exit_settings(_target(30.0, 3))
        await insert_test_trade(
            db,
            backtest_run_id=bt_run,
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
        result = await svc.check_exits("MES", 25010.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 0

        # Price below entry by 30+ pts — should trigger
        result2 = await svc.check_exits("MES", 24965.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result2.partial_close_exits) == 1
        assert result2.partial_close_exits[0].quantity == 3

    @pytest.mark.asyncio
    async def test_target_quantity_capped_at_remaining(self, db, bt_run):
        """Target wants 6 contracts but only 3 remain — caps at 3."""
        exit_settings = _unified_exit_settings(_target(20.0, 6))
        await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=25000.0,
            quantity=6,
            initial_quantity=6,
            remaining_quantity=3,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        result = await svc.check_exits("MES", 25025.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].quantity == 3

    @pytest.mark.asyncio
    async def test_no_targets_when_remaining_is_zero(self, db, bt_run):
        """No exits when remaining_quantity is 0."""
        exit_settings = _unified_exit_settings(_target(20.0, 3))
        await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=25000.0,
            quantity=6,
            initial_quantity=6,
            remaining_quantity=0,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        result = await svc.check_exits("MES", 25025.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 0

    @pytest.mark.asyncio
    async def test_filled_target_skipped_by_monitoring(self, db, bt_run):
        """A pre-filled target is skipped entirely during monitoring."""
        exit_settings = json.dumps(
            {
                "stop_loss": {"initial": 50.0},
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 3,
                        "level": "custom",
                        "origin": "manual",
                        "status": "filled",
                    },
                    {
                        "points": 40.0,
                        "quantity": 3,
                        "level": "D21EMA",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            }
        )
        await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=9,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Price exceeds both, but first is filled
        result = await svc.check_exits("MES", 25045.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].exit_reason == "tp:D21EMA"

    @pytest.mark.asyncio
    async def test_exact_reproduction_of_original_bug(self, db, bt_run):
        """
        Reproduce the original bug: 12 contracts, 2 targets, price past first.
        With the old system, the wrong target got consumed by list position.
        With the new system, mark_target_filled matches by points + level.
        """
        exit_settings = _unified_exit_settings(
            _target(62.01, 3),
            _target(405.0, 6),
        )
        trade_id = await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            ticker="MNQ",
            entry_price=25027.58,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context(ticker="MNQ")

        # Tick 1: first target triggers
        result = await svc.check_exits("MNQ", 25090.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].quantity == 3
        assert result.partial_close_exits[0].exit_reason == "tp:custom"

        # Consume (fixture state)
        repo = TradeRepository(db)
        await db.execute(
            "UPDATE keryx_trades SET remaining_quantity = 9 WHERE id = $1", UUID(trade_id)
        )
        await repo.mark_target_filled(UUID(trade_id), 62.01, "custom")

        # Tick 2: first target consumed, second not reached
        result2 = await svc.check_exits("MNQ", 25090.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result2.partial_close_exits) == 0

        # Tick 3: still no re-trigger
        result3 = await svc.check_exits("MNQ", 25090.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result3.partial_close_exits) == 0

        # Tick 4: second target fires (405 pts from entry = 25432.58)
        result4 = await svc.check_exits("MNQ", 25435.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result4.partial_close_exits) == 1
        assert result4.partial_close_exits[0].quantity == 6

    @pytest.mark.asyncio
    async def test_out_of_order_targets_correct_one_fires(self, db, bt_run):
        """
        Targets stored as [120 pts, 40 pts]. Price at 45 pts.
        Only the 40 pt target fires. 120 pt target stays pending.
        After consumption, next tick at 45 pts produces zero exits.
        """
        exit_settings = _unified_exit_settings(
            _target(120.0, 3, "D21EMA", "auto"),
            _target(40.0, 3, "custom"),
        )
        trade_id = await insert_test_trade(
            db,
            backtest_run_id=bt_run,
            entry_price=25000.0,
            quantity=12,
            initial_quantity=12,
            remaining_quantity=12,
            exit_settings=exit_settings,
        )

        svc = TradeMonitoringService(db, _make_system_config())
        tc = _make_time_context()

        # Only 40 pt target fires
        result = await svc.check_exits("MES", 25045.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].exit_reason == "tp:custom"

        # Consume the 40 pt target (fixture state)
        repo = TradeRepository(db)
        await db.execute(
            "UPDATE keryx_trades SET remaining_quantity = 9 WHERE id = $1", UUID(trade_id)
        )
        await repo.mark_target_filled(UUID(trade_id), 40.0, "custom")

        # Same price — zero exits (40 pt consumed, 120 pt not reached)
        result2 = await svc.check_exits("MES", 25045.0, time_context=tc, backtest_run_id=bt_run)
        assert len(result2.partial_close_exits) == 0

        # Verify 120 pt target is still pending
        trade = await db.fetchrow(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
        es = json.loads(trade["exit_settings"])
        d21 = [t for t in es["targets"] if t["level"] == "D21EMA"][0]
        assert d21["status"] == "pending"
