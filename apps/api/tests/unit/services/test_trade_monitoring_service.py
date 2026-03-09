"""
Unit tests for TradeMonitoringService.

Uses db fixture (testcontainers) — see test_trade_opening_invariant.py for pattern.

Tests exit condition checking including:
- EMA exit with reclaim window (state machine)
- Tighter stop trigger and exit
- Priority of exits (CB > stop loss > EMA)
- EOD close with extended hours

These tests insert real trades with real exit_settings JSONB into a real
PostgreSQL database, then verify actual exit decisions AND database state changes.
Only true externals are mocked: TimeContext (deterministic time).

EMA Exit State Machine:
1. Trade opens on RIGHT side (or has reclaimed) → monitor for LOSS
2. Trade opens on WRONG side → monitor for RECLAIM
3. RECLAIM: price crosses to right side → start timer → held for X min → reclaimed
4. LOSS: price crosses loss_buffer past EMA to wrong side → exit
"""

import json
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from constants.market import PT_TZ
from context import TimeContext
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_monitoring_service import TradeMonitoringService
from tests.unit.conftest import insert_test_level, insert_test_trade

PT = PT_TZ


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """Skip trade log writes — TradeLogRepository needs a pool, tests use a single connection."""
    enable_skip_mode()
    yield
    disable_skip_mode()


# EMA exit config (without stop_loss — stop_loss.price varies per trade)
_EMA_EXIT_CONFIG = {
    "enabled": True,
    "timeframe": "5m",
    "period": 8,
    "reclaim_minutes": 10,
    "loss_buffer_points": 3.0,
}

_STOP_LOSS_POINTS_FOR_EMA = 15.0


async def _insert_ema_trade(
    db,
    *,
    direction: str = "long",
    entry_price: float = 6955.0,
    ema_at_open: float = 6950.0,
    exit_settings: str | None = None,
    ema_reclaim_start: datetime | None = None,
    ema_reclaimed: bool = False,
    tighter_stop_triggered: bool = False,
) -> str:
    """Insert an open trade with EMA exit settings. Returns trade_id string.

    When exit_settings is None, builds default EMA exit settings with
    stop_loss.price computed from entry_price and direction.
    """
    if exit_settings is None:
        is_long = direction == "long"
        stop_price = (
            entry_price - _STOP_LOSS_POINTS_FOR_EMA
            if is_long
            else entry_price + _STOP_LOSS_POINTS_FOR_EMA
        )
        exit_settings = json.dumps(
            {
                "stop_loss": {"price": stop_price},
                "ema_exit": _EMA_EXIT_CONFIG,
            }
        )
    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account,
            status, opened_at, exit_settings, ema_at_open,
            ema_reclaim_start, ema_reclaimed, tighter_stop_triggered,
            peak_pnl_pts, max_drawdown_pts
        ) VALUES ($1, 'MES', $2, $3, 'Test', 'open', $4, $5, $6, $7, $8, $9, 0, 0)
        """,
        trade_id,
        direction,
        Decimal(str(entry_price)),
        datetime(2026, 1, 23, 7, 30, tzinfo=PT),
        exit_settings,
        Decimal(str(ema_at_open)),
        ema_reclaim_start,
        ema_reclaimed,
        tighter_stop_triggered,
    )
    return str(trade_id)


# =============================================================================
# Test: EMA Exit with EMA (long trades)
# =============================================================================


class TestEmaExitWithEma:
    """
    Test EMA exit when long trade HAS the EMA (opened on right side).
    When trade has EMA, it monitors for LOSS:
    - If price crosses loss_buffer past EMA → exit
    """

    @pytest.mark.asyncio
    async def test_long_above_ema_no_exit(self, db):
        """Long trade above EMA should not trigger exit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Long at 6955, EMA at 6950 → has EMA (entry > ema_at_open)
        await _insert_ema_trade(db, entry_price=6955.0, ema_at_open=6950.0)
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,  # Well above EMA
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_long_slightly_below_ema_no_exit(self, db):
        """Long trade slightly below EMA (within buffer) should not exit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await _insert_ema_trade(db, entry_price=6955.0, ema_at_open=6950.0)
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6948.0,  # 2 pts below EMA (within 3pt buffer)
            time_context=tc,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_long_below_buffer_triggers_exit(self, db):
        """Long trade crossing loss buffer should trigger EMA exit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await _insert_ema_trade(db, entry_price=6955.0, ema_at_open=6950.0)
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6946.0,  # 4 pts below EMA (beyond 3pt buffer)
            time_context=tc,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "lost_ema"


# =============================================================================
# Test: EMA Exit needs reclaim (long trades)
# =============================================================================


class TestEmaExitNeedsReclaim:
    """
    Test EMA exit when long trade NEEDS to reclaim EMA (opened on wrong side).
    State machine:
    - Price crosses to right side → start reclaim window
    - Held for reclaim_minutes → reclaimed (now monitor for loss)
    - Drops back to wrong side → reclaim failed (reset)
    """

    @pytest.mark.asyncio
    async def test_long_crosses_above_starts_reclaim_window(self, db):
        """Long trade crossing above EMA should start reclaim window.

        Verifies ema_reclaim_start is actually set in the database.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Long at 6945, EMA at 6950 → needs reclaim (entry < ema_at_open)
        trade_id = await _insert_ema_trade(db, entry_price=6945.0, ema_at_open=6950.0)
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6955.0,  # Crossed above EMA
            time_context=tc,
        )

        assert len(result.exits) == 0

        # Verify DB state: ema_reclaim_start should be set
        row = await db.fetchrow(
            "SELECT ema_reclaim_start FROM trades WHERE id = $1", UUID(trade_id)
        )
        assert row["ema_reclaim_start"] is not None

    @pytest.mark.asyncio
    async def test_long_held_above_confirms_reclaim(self, db):
        """Long trade held above EMA for reclaim_minutes should confirm reclaim.

        Verifies ema_reclaimed=True and ema_reclaim_start=NULL in DB.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Reclaim window started 11 minutes ago (window is 10 min)
        reclaim_start = PT.localize(datetime(2026, 1, 23, 9, 49, 0))
        trade_id = await _insert_ema_trade(
            db, entry_price=6945.0, ema_at_open=6950.0, ema_reclaim_start=reclaim_start
        )
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6955.0,  # Still above EMA
            time_context=tc,
        )

        assert len(result.exits) == 0

        # Verify DB state: ema_reclaimed=True, ema_reclaim_start cleared
        row = await db.fetchrow(
            "SELECT ema_reclaimed, ema_reclaim_start FROM trades WHERE id = $1", UUID(trade_id)
        )
        assert row["ema_reclaimed"] is True
        assert row["ema_reclaim_start"] is None

    @pytest.mark.asyncio
    async def test_long_drops_back_fails_reclaim(self, db):
        """Long trade dropping back below EMA during reclaim window should fail.

        Verifies ema_reclaim_start is cleared in DB.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Reclaim window started 5 minutes ago (still within window)
        reclaim_start = PT.localize(datetime(2026, 1, 23, 9, 55, 0))
        trade_id = await _insert_ema_trade(
            db, entry_price=6945.0, ema_at_open=6950.0, ema_reclaim_start=reclaim_start
        )
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6948.0,  # Dropped back below EMA
            time_context=tc,
        )

        assert len(result.exits) == 0

        # Verify DB state: ema_reclaim_start should be cleared
        row = await db.fetchrow(
            "SELECT ema_reclaim_start FROM trades WHERE id = $1", UUID(trade_id)
        )
        assert row["ema_reclaim_start"] is None


# =============================================================================
# Test: Tighter Stop + EMA interaction
# =============================================================================


class TestTighterStopAndEmaInteraction:
    """
    Test interaction between tighter stop (at entry) and EMA exit.
    When tighter stop is active (stop_loss.price=entry), the stop fires before EMA check.
    """

    @pytest.mark.asyncio
    async def test_stop_loss_at_tighter_stop_fires_before_ema(self, db):
        """When tighter stop (at entry) is hit, it fires before EMA check."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Long at 6949, EMA at 6945, tighter stop triggered (stop at entry = 6949)
        tighter_stop_settings = json.dumps(
            {
                "stop_loss": {
                    "price": 6949.0,  # Stop moved to entry (tighter stop)
                    "tighter": {
                        "trigger_points": 10.0,
                        "stop_points": 0.0,
                    },
                },
                "ema_exit": _EMA_EXIT_CONFIG,
            }
        )
        await _insert_ema_trade(
            db,
            entry_price=6949.0,
            ema_at_open=6945.0,
            exit_settings=tighter_stop_settings,
            tighter_stop_triggered=True,
        )
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6946.0,  # Below entry (6949), stop_loss.price=6949 → fires
            time_context=tc,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "tighter_stop"

    @pytest.mark.asyncio
    async def test_tighter_stop_exit_when_ema_ok(self, db):
        """Stop loss at entry (tighter stop) should trigger even when price is above EMA."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Long at 6949, tighter stop at entry = 6949
        tighter_stop_settings = json.dumps(
            {
                "stop_loss": {
                    "price": 6949.0,  # Stop moved to entry (tighter stop)
                    "tighter": {
                        "trigger_points": 10.0,
                        "stop_points": 0.0,
                    },
                },
                "ema_exit": _EMA_EXIT_CONFIG,
            }
        )
        await _insert_ema_trade(
            db,
            entry_price=6949.0,
            ema_at_open=6945.0,
            exit_settings=tighter_stop_settings,
            tighter_stop_triggered=True,
        )
        await insert_test_level(db, name="5m8EMA", price=6945.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        # Price at 6949 = entry, EMA at 6945 (price above EMA = OK)
        # But stop_loss.price=6949 means stop at entry → triggers
        result = await service.check_exits(ticker="MES", current_price=6949.0, time_context=tc)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "tighter_stop"


# =============================================================================
# Test: Manual Stop Edit Does NOT Re-trigger Tighter Stop
# =============================================================================

_TIGHTER_STOP_SETTINGS = json.dumps(
    {
        "stop_loss": {
            "price": 5995.0,  # Manually edited stop (entry 6000 - 5 pts)
            "tighter": {
                "enabled": True,
                "trigger_points": 10.0,
                "stop_points": 3.0,
            },
        },
    }
)


class TestManualStopPreservation:
    """
    Regression test: manual stop edit must not be overwritten by tighter stop.

    Before the fix, update_trade_stop_loss() reset tighter_stop_triggered
    to false. On the next price tick, check_tighter_stop() would see
    already_triggered=false, and if the trade was still in profit past the
    trigger threshold, it would immediately re-trigger and overwrite the manual
    stop with the profile's configured tighter_stop.stop_points value.
    """

    @pytest.mark.asyncio
    async def test_manual_stop_not_overwritten_by_tighter_stop(self, db):
        """After manual stop edit, tighter stop should NOT re-trigger."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Long at 6000, tighter stop already fired (moved stop to 3 pts).
        # User manually edits stop to 5 pts. tighter_stop_triggered stays True.
        trade_id = await insert_test_trade(
            db,
            entry_price=6000.0,
            direction="long",
            exit_settings=_TIGHTER_STOP_SETTINGS,
        )
        # Simulate: tighter stop already fired, then user manually edited stop
        await db.execute(
            "UPDATE trades SET tighter_stop_triggered = TRUE WHERE id = $1::uuid",
            trade_id,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        # Price at 6015 = 15 pts profit, well above trigger_points=10
        result = await service.check_exits(
            ticker="MES",
            current_price=6015.0,
            time_context=tc,
        )

        # Tighter stop must NOT re-trigger — it already fired
        assert len(result.tighter_stop_triggers) == 0
        assert len(result.exits) == 0


# =============================================================================
# Test: SHORT Direction EMA Exit
# =============================================================================


class TestShortEmaExitWithEma:
    """
    Test EMA exit for SHORT trades that HAVE the EMA (opened below EMA).
    For shorts: right side = below EMA, wrong side = above EMA.
    Loss trigger = price rises above EMA + buffer.
    """

    @pytest.mark.asyncio
    async def test_short_below_ema_no_exit(self, db):
        """Short trade below EMA should not trigger exit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Short at 6945, EMA at 6950 → has EMA (entry < ema_at_open for short = right side)
        await _insert_ema_trade(db, direction="short", entry_price=6945.0, ema_at_open=6950.0)
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6940.0,  # Well below EMA (good for short)
            time_context=tc,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_short_slightly_above_ema_no_exit(self, db):
        """Short trade slightly above EMA (within buffer) should not exit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await _insert_ema_trade(db, direction="short", entry_price=6945.0, ema_at_open=6950.0)
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6952.0,  # 2 pts above EMA (within 3pt buffer)
            time_context=tc,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_short_above_buffer_triggers_exit(self, db):
        """Short trade crossing above EMA + buffer should trigger EMA exit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await _insert_ema_trade(db, direction="short", entry_price=6945.0, ema_at_open=6950.0)
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6954.0,  # 4 pts above EMA (beyond 3pt buffer)
            time_context=tc,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "lost_ema"


# =============================================================================
# Test: SHORT EMA reclaim
# =============================================================================


class TestShortEmaExitNeedsReclaim:
    """
    Test EMA exit for SHORT trades that NEED to reclaim (opened above EMA).
    For shorts opening above EMA:
    - Need to reclaim by crossing below EMA
    - Reclaim confirmed after holding below for reclaim_minutes
    - Reclaim fails if price rises back above EMA during window
    """

    @pytest.mark.asyncio
    async def test_short_crosses_below_starts_reclaim_window(self, db):
        """Short trade crossing below EMA should start reclaim window."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Short at 6955, EMA at 6950 → needs reclaim (entry > ema_at_open for short)
        trade_id = await _insert_ema_trade(
            db, direction="short", entry_price=6955.0, ema_at_open=6950.0
        )
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6945.0,  # Crossed below EMA (right side for short)
            time_context=tc,
        )

        assert len(result.exits) == 0
        row = await db.fetchrow(
            "SELECT ema_reclaim_start FROM trades WHERE id = $1", UUID(trade_id)
        )
        assert row["ema_reclaim_start"] is not None

    @pytest.mark.asyncio
    async def test_short_held_below_confirms_reclaim(self, db):
        """Short trade held below EMA for reclaim_minutes should confirm reclaim."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        reclaim_start = PT.localize(datetime(2026, 1, 23, 9, 49, 0))
        trade_id = await _insert_ema_trade(
            db,
            direction="short",
            entry_price=6955.0,
            ema_at_open=6950.0,
            ema_reclaim_start=reclaim_start,
        )
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6945.0,  # Still below EMA (right side for short)
            time_context=tc,
        )

        assert len(result.exits) == 0
        row = await db.fetchrow(
            "SELECT ema_reclaimed, ema_reclaim_start FROM trades WHERE id = $1", UUID(trade_id)
        )
        assert row["ema_reclaimed"] is True
        assert row["ema_reclaim_start"] is None

    @pytest.mark.asyncio
    async def test_short_drops_back_fails_reclaim(self, db):
        """Short trade rising back above EMA during reclaim window should fail."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        reclaim_start = PT.localize(datetime(2026, 1, 23, 9, 55, 0))
        trade_id = await _insert_ema_trade(
            db,
            direction="short",
            entry_price=6955.0,
            ema_at_open=6950.0,
            ema_reclaim_start=reclaim_start,
        )
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6952.0,  # Rose back above EMA (wrong side for short)
            time_context=tc,
        )

        assert len(result.exits) == 0
        row = await db.fetchrow(
            "SELECT ema_reclaim_start FROM trades WHERE id = $1", UUID(trade_id)
        )
        assert row["ema_reclaim_start"] is None


# =============================================================================
# Test: EOD Close with extended hours
# =============================================================================


# =============================================================================
# Test: Scale-Out Targets (manual price targets from UI)
# =============================================================================


class TestTakeProfitTargets:
    """
    Test take-profit targets set manually via the PriceTargetEditor UI.
    These are stored in exit_settings.targets and should trigger
    partial exits when price reaches the target.
    """

    @pytest.mark.asyncio
    async def test_short_tp_triggers_when_price_below_target(self, db):
        """SHORT trade should trigger partial close when price drops to/below target."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 25234.25},  # short entry 25209.25 + 25
                "targets": [
                    {
                        "points": 106.25,
                        "quantity": 6,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    }
                ],
            }
        )
        await insert_test_trade(
            db,
            ticker="MNQ",
            direction="short",
            entry_price=25209.25,
            exit_settings=exit_settings,
            quantity=6,
        )

        tc = TimeContext(ticker="MNQ", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        # Price at 25100.75, target at 25209.25 - 106.25 = 25103.00
        result = await service.check_exits(ticker="MNQ", current_price=25100.75, time_context=tc)

        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].exit_reason == "tp:custom"
        assert result.partial_close_exits[0].quantity == 6

    @pytest.mark.asyncio
    async def test_long_tp_triggers_when_price_above_target(self, db):
        """LONG trade should trigger partial close when price rises to/above target."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6875.0},  # long entry 6900 - 25
                "targets": [
                    {
                        "points": 50.0,
                        "quantity": 3,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    }
                ],
            }
        )
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=3,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        # Price at 6951, target at 6900 + 50 = 6950
        result = await service.check_exits(ticker="MES", current_price=6951.0, time_context=tc)

        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].exit_reason == "tp:custom"
        assert result.partial_close_exits[0].quantity == 3

    @pytest.mark.asyncio
    async def test_tp_does_not_trigger_before_target(self, db):
        """Scale-out should NOT trigger when price hasn't reached target."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 25234.25},  # short entry 25209.25 + 25
                "targets": [
                    {
                        "points": 106.25,
                        "quantity": 6,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    }
                ],
            }
        )
        await insert_test_trade(
            db,
            ticker="MNQ",
            direction="short",
            entry_price=25209.25,
            exit_settings=exit_settings,
            quantity=6,
        )

        tc = TimeContext(ticker="MNQ", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        # Price at 25110 — still above target of 25103
        result = await service.check_exits(ticker="MNQ", current_price=25110.0, time_context=tc)

        assert len(result.partial_close_exits) == 0

    @pytest.mark.asyncio
    async def test_multiple_tp_targets(self, db):
        """Multiple targets at different levels should each trigger independently."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6875.0},  # long entry 6900 - 25
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 2,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    },
                    {
                        "points": 40.0,
                        "quantity": 2,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    },
                ],
            }
        )
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=4,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        # Price at 6945 — both targets hit (6920 and 6940)
        result = await service.check_exits(ticker="MES", current_price=6945.0, time_context=tc)

        assert len(result.partial_close_exits) == 2
        assert result.partial_close_exits[0].quantity == 2
        assert result.partial_close_exits[1].quantity == 2

    @pytest.mark.asyncio
    async def test_tp_quantity_capped_by_remaining(self, db):
        """Scale-out quantity should not exceed remaining_quantity."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6875.0},  # long entry 6900 - 25
                "targets": [
                    {
                        "points": 50.0,
                        "quantity": 6,
                        "level": "custom",
                        "origin": "manual",
                        "status": "pending",
                    }
                ],
            }
        )
        # Only 3 remaining out of 6 initial
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=6,
            remaining_quantity=3,
            initial_quantity=6,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        result = await service.check_exits(ticker="MES", current_price=6960.0, time_context=tc)

        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].quantity == 3  # Capped at remaining


class TestEodCloseExtendedHours:
    """
    Test EOD close behavior with close_trades_at_end_of_rth.

    RTH (default): EOD close at 12:59 PT (1 min before market close)
    close_trades_at_end_of_rth=False: NO EOD close — trades carry over between days.
    """

    @pytest.mark.asyncio
    async def test_rth_eod_close_at_1259(self, db):
        """RTH mode: trade should EOD-close at 12:59 PT."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 12, 59, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
            close_trades_at_end_of_rth=True,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "eod_close"

    @pytest.mark.asyncio
    async def test_rth_eod_closes_extended_hours_trade(self, db):
        """RTH mode: trade opened during extended hours is also EOD-closed."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 13, 5, tzinfo=PT),  # After EOD
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 13, 10, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
            close_trades_at_end_of_rth=True,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "eod_close"

    @pytest.mark.asyncio
    async def test_rth_eod_closes_all_trades(self, db):
        """RTH mode: at EOD, close ALL open trades (both RTH and extended)."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )
        await insert_test_trade(
            db,
            status="open",
            entry_price=6955.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 13, 5, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 13, 10, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
            close_trades_at_end_of_rth=True,
        )

        assert len(result.exits) == 2
        assert all(e.reason == "eod_close" for e in result.exits)

    @pytest.mark.asyncio
    async def test_extended_no_eod_close_at_1259(self, db):
        """Extended hours: trade should NOT EOD-close at 12:59 PT."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 12, 59, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_extended_no_eod_close_at_1414(self, db):
        """Extended hours: trade should NOT EOD-close at 14:14 PT."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 14, 14, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_extended_no_eod_close_at_1600(self, db):
        """Extended hours: trade should NOT EOD-close at 16:00 PT."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 16, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_extended_stop_loss_still_triggers(self, db):
        """Extended hours: stop loss must still trigger — only EOD close is disabled."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 14, 0, 0)))

        # Price dropped to stop_loss.price=6935 (entry 6950 - 15)
        result = await service.check_exits(
            ticker="MES",
            current_price=6935.0,  # 6950 - 15 = 6935
            time_context=tc,
            close_trades_at_end_of_rth=False,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"

    @pytest.mark.asyncio
    async def test_extended_stop_loss_after_rth(self, db):
        """Extended hours: stop loss triggers even at 16:00 PT (after RTH close)."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 16, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6930.0,  # 20 pts below entry
            time_context=tc,
            close_trades_at_end_of_rth=False,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"


class TestEodCloseDefaultTrue:
    """
    Verify close_trades_at_end_of_rth defaults to True (business default).

    The default matches the Pydantic model default — most users want EOD close.
    Callers that want to keep trades open must explicitly pass False.
    """

    @pytest.mark.asyncio
    async def test_default_closes_at_eod(self, db):
        """Without explicit close_trades_at_end_of_rth, trades close at EOD."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        # 12:59 PT = EOD close time
        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 12, 59, 0)))

        # Call without close_trades_at_end_of_rth — should default to True
        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "eod_close"

    @pytest.mark.asyncio
    async def test_explicit_false_keeps_open(self, db):
        """Explicit close_trades_at_end_of_rth=False keeps trades open at EOD."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss": {"price": 6935.0}}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 12, 59, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
        )

        assert len(result.exits) == 0


class TestRemainderTPWithQuantity:
    """
    Test remainder TP with explicit quantity (runner support).

    When remainder has a `quantity` field, only that many contracts are closed,
    leaving the rest as runners. Without `quantity`, all remaining are closed
    (backward compat).
    """

    @pytest.mark.asyncio
    async def test_remainder_target_with_quantity_closes_specified_amount(self, db):
        """Remainder with quantity=3 on 6-contract trade after KL TP took 2 → closes 3, leaves 1."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6875.0},  # long entry 6900 - 25
                "targets": [
                    {
                        "points": 30.0,
                        "quantity": 2,
                        "level": "prior_rth_high",
                        "origin": "auto",
                        "status": "pending",
                    },
                    {
                        "points": 50.0,
                        "quantity": 3,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            }
        )
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=6,
            remaining_quantity=6,
            initial_quantity=6,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        # Price at 6955 → both KL TP (30 pts) and remainder (50 pts) hit
        result = await service.check_exits(ticker="MES", current_price=6955.0, time_context=tc)

        assert len(result.partial_close_exits) == 2
        # First: KL TP closes 2
        assert result.partial_close_exits[0].exit_reason == "tp:prior_rth_high"
        assert result.partial_close_exits[0].quantity == 2
        # Second: remainder closes 3 (not all remaining 4)
        assert result.partial_close_exits[1].exit_reason == "tp:remainder"
        assert result.partial_close_exits[1].quantity == 3

    @pytest.mark.asyncio
    async def test_remainder_target_without_quantity_closes_all_remaining(self, db):
        """Backward compat: no quantity field → closes all remaining."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6875.0},  # long entry 6900 - 25
                "targets": [
                    {
                        "points": 40.0,
                        "quantity": 0,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            }
        )
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=4,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        result = await service.check_exits(ticker="MES", current_price=6945.0, time_context=tc)

        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].exit_reason == "tp:remainder"
        assert result.partial_close_exits[0].quantity == 4  # All remaining

    @pytest.mark.asyncio
    async def test_remainder_target_quantity_capped_by_remaining(self, db):
        """Remainder quantity=5 but only 3 remaining → closes 3."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6875.0},  # long entry 6900 - 25
                "targets": [
                    {
                        "points": 40.0,
                        "quantity": 5,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            }
        )
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=6,
            remaining_quantity=3,
            initial_quantity=6,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        result = await service.check_exits(ticker="MES", current_price=6945.0, time_context=tc)

        assert len(result.partial_close_exits) == 1
        assert result.partial_close_exits[0].quantity == 3  # Capped at remaining

    @pytest.mark.asyncio
    async def test_key_level_then_remainder_then_runner(self, db):
        """Full 3-tier: KL TP closes 2, remainder closes 3, 1 runner left (not exited by TP)."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6800.0},  # long entry 6900 - 100
                "targets": [
                    {
                        "points": 25.0,
                        "quantity": 2,
                        "level": "settlement",
                        "origin": "auto",
                        "status": "pending",
                    },
                    {
                        "points": 40.0,
                        "quantity": 3,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            }
        )
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=6,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        # Price at 6945 → both KL (25 pts) and remainder (40 pts) hit
        result = await service.check_exits(ticker="MES", current_price=6945.0, time_context=tc)

        # KL takes 2, remainder takes 3, 1 runner left
        assert len(result.partial_close_exits) == 2
        total_closed = sum(e.quantity for e in result.partial_close_exits)
        assert total_closed == 5  # 1 runner remains

    @pytest.mark.asyncio
    async def test_remainder_target_quantity_zero_remaining_no_exit(self, db):
        """After KL TP closes all contracts, remainder check is skipped."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6875.0},  # long entry 6900 - 25
                "targets": [
                    {
                        "points": 30.0,
                        "quantity": 4,
                        "level": "prior_rth_high",
                        "origin": "auto",
                        "status": "filled",
                    },
                    {
                        "points": 50.0,
                        "quantity": 2,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            }
        )
        # remaining_quantity is 0 — KL already closed everything
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=4,
            remaining_quantity=0,
            initial_quantity=4,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        result = await service.check_exits(ticker="MES", current_price=6960.0, time_context=tc)

        assert len(result.partial_close_exits) == 0

    @pytest.mark.asyncio
    async def test_runner_exits_on_stop_loss(self, db):
        """Runner (1 contract left after KL+remainder) still exits on stop loss."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6885.0},  # long entry 6900 - 15
                "targets": [
                    {
                        "points": 40.0,
                        "quantity": 2,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "filled",
                    },
                ],
            }
        )
        # 1 runner remaining after previous partial exits
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=3,
            remaining_quantity=1,
            initial_quantity=3,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))

        # Price dropped 15 pts below entry → stop loss
        result = await service.check_exits(ticker="MES", current_price=6885.0, time_context=tc)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"

    @pytest.mark.asyncio
    async def test_runner_exits_on_eod(self, db):
        """Runner still exits on EOD close."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6800.0},  # long entry 6900 - 100
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "remainder": {
                        "enabled": True,
                        "points": 40.0,
                        "quantity": 2,
                    },
                },
            }
        )
        # 1 runner remaining
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=3,
            remaining_quantity=1,
            initial_quantity=3,
        )

        # EOD time: 12:59 PT
        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 12, 59, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6920.0,
            time_context=tc,
            close_trades_at_end_of_rth=True,
        )

        eod_exits = [e for e in result.exits if e.reason == "eod_close"]
        assert len(eod_exits) == 1


class TestEodMarginTrimming:
    """EOD margin trimming: close excess contracts to meet overnight limit."""

    @pytest.mark.asyncio
    async def test_no_trimming_when_within_limit(self, db):
        """No trades closed when contracts within overnight limit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps({"stop_loss": {"price": 6800.0}})
        await insert_test_trade(
            db, direction="long", entry_price=6900.0, exit_settings=exit_settings
        )
        await insert_test_trade(
            db, direction="long", entry_price=6910.0, exit_settings=exit_settings
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 12, 59, 0)))
        result = await service.check_exits(
            ticker="MES",
            current_price=6920.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
            max_open_contracts_overnight=3,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_trims_least_profitable_first(self, db):
        """Closes least profitable trades first to meet overnight limit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps({"stop_loss": {"price": 6800.0}})
        # Trade A: entry 6900, price 6920 → +20 pts (most profitable)
        trade_a = await insert_test_trade(
            db, direction="long", entry_price=6900.0, exit_settings=exit_settings
        )
        # Trade B: entry 6915, price 6920 → +5 pts (medium)
        trade_b = await insert_test_trade(
            db, direction="long", entry_price=6915.0, exit_settings=exit_settings
        )
        # Trade C: entry 6925, price 6920 → -5 pts (least profitable)
        trade_c = await insert_test_trade(
            db, direction="long", entry_price=6925.0, exit_settings=exit_settings
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 12, 59, 0)))
        result = await service.check_exits(
            ticker="MES",
            current_price=6920.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
            max_open_contracts_overnight=1,
        )

        assert len(result.exits) == 2
        closed_ids = {str(e.trade_id) for e in result.exits}
        assert str(trade_a) not in closed_ids
        assert str(trade_b) in closed_ids
        assert str(trade_c) in closed_ids
        assert all(e.reason == "close_eod_due_to_margin_reqts" for e in result.exits)

    @pytest.mark.asyncio
    async def test_no_trimming_when_overnight_limit_none(self, db):
        """No trimming when max_open_contracts_overnight is None."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps({"stop_loss": {"price": 6800.0}})
        await insert_test_trade(
            db, direction="long", entry_price=6900.0, exit_settings=exit_settings
        )
        await insert_test_trade(
            db, direction="long", entry_price=6910.0, exit_settings=exit_settings
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 12, 59, 0)))
        result = await service.check_exits(
            ticker="MES",
            current_price=6930.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
            max_open_contracts_overnight=None,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_eod_close_supersedes_margin_trim(self, db):
        """When close_trades_at_end_of_rth=True, all close via eod_close, not margin trim."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps({"stop_loss": {"price": 6800.0}})
        await insert_test_trade(
            db, direction="long", entry_price=6900.0, exit_settings=exit_settings
        )
        await insert_test_trade(
            db, direction="long", entry_price=6910.0, exit_settings=exit_settings
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 12, 59, 0)))
        result = await service.check_exits(
            ticker="MES",
            current_price=6920.0,
            time_context=tc,
            close_trades_at_end_of_rth=True,
            max_open_contracts_overnight=1,
        )

        assert len(result.exits) == 2
        assert all(e.reason == "eod_close" for e in result.exits)

    @pytest.mark.asyncio
    async def test_margin_trim_with_multi_contract_trades(self, db):
        """Trimming accounts for remaining_quantity per trade."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps({"stop_loss": {"price": 6800.0}})
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=3,
            remaining_quantity=3,
            initial_quantity=3,
        )
        trade_b = await insert_test_trade(
            db,
            direction="long",
            entry_price=6925.0,
            exit_settings=exit_settings,
            quantity=2,
            remaining_quantity=2,
            initial_quantity=2,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 12, 59, 0)))
        result = await service.check_exits(
            ticker="MES",
            current_price=6920.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
            max_open_contracts_overnight=3,
        )

        # Total: 5 contracts, limit: 3 → close least profitable (B: 2 contracts)
        assert len(result.exits) == 1
        assert str(result.exits[0].trade_id) == str(trade_b)
        assert result.exits[0].reason == "close_eod_due_to_margin_reqts"

    @pytest.mark.asyncio
    async def test_margin_trim_not_before_eod(self, db):
        """Margin trimming only fires at EOD time, not during the day."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps({"stop_loss": {"price": 6800.0}})
        await insert_test_trade(
            db, direction="long", entry_price=6900.0, exit_settings=exit_settings
        )
        await insert_test_trade(
            db, direction="long", entry_price=6910.0, exit_settings=exit_settings
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 10, 0, 0)))
        result = await service.check_exits(
            ticker="MES",
            current_price=6930.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
            max_open_contracts_overnight=1,
        )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_margin_trim_with_partial_close(self, db):
        """Trade with partial closes counts remaining_quantity correctly."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        exit_settings = json.dumps({"stop_loss": {"price": 6800.0}})
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6900.0,
            exit_settings=exit_settings,
            quantity=5,
            remaining_quantity=2,
            initial_quantity=5,
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 3, 4, 12, 59, 0)))
        result = await service.check_exits(
            ticker="MES",
            current_price=6920.0,
            time_context=tc,
            close_trades_at_end_of_rth=False,
            max_open_contracts_overnight=2,
        )

        assert len(result.exits) == 0
