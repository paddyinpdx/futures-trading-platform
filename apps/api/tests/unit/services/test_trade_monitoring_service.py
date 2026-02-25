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


# Shared exit_settings for EMA tests
_EMA_EXIT_SETTINGS = json.dumps(
    {
        "stop_loss_points": 15.0,
        "ema_exit": {
            "enabled": True,
            "timeframe": "5m",
            "period": 8,
            "reclaim_minutes": 10,
            "loss_buffer_points": 3.0,
        },
    }
)

_EMA_AND_TIGHTER_STOP_SETTINGS = json.dumps(
    {
        "stop_loss_points": 0,  # Stop moved to entry (tighter stop)
        "take_profit": {
            "tighter_stop": {
                "trigger_points": 10.0,
                "stop_points": 0.0,
            },
        },
        "ema_exit": {
            "enabled": True,
            "timeframe": "5m",
            "period": 8,
            "reclaim_minutes": 10,
            "loss_buffer_points": 3.0,
        },
    }
)


async def _insert_ema_trade(
    db,
    *,
    direction: str = "long",
    entry_price: float = 6955.0,
    ema_at_open: float = 6950.0,
    exit_settings: str = _EMA_EXIT_SETTINGS,
    ema_reclaim_start: datetime | None = None,
    ema_reclaimed: bool = False,
    tighter_stop_triggered: bool = False,
) -> str:
    """Insert an open trade with EMA exit settings. Returns trade_id string."""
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
    When tighter stop is active (stop_loss_points=0), the stop fires before EMA check.
    """

    @pytest.mark.asyncio
    async def test_stop_loss_at_tighter_stop_fires_before_ema(self, db):
        """When tighter stop (at entry) is hit, it fires before EMA check."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # Long at 6949, EMA at 6945, tighter stop triggered (stop at entry)
        await _insert_ema_trade(
            db,
            entry_price=6949.0,
            ema_at_open=6945.0,
            exit_settings=_EMA_AND_TIGHTER_STOP_SETTINGS,
            tighter_stop_triggered=True,
        )
        await insert_test_level(db, name="5m8EMA", price=6950.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        result = await service.check_exits(
            ticker="MES",
            current_price=6946.0,  # Below entry (6949), stop_loss_points=0 → fires
            time_context=tc,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "tighter_stop"

    @pytest.mark.asyncio
    async def test_tighter_stop_exit_when_ema_ok(self, db):
        """Stop loss at entry (tighter stop) should trigger even when price is above EMA."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await _insert_ema_trade(
            db,
            entry_price=6949.0,
            ema_at_open=6945.0,
            exit_settings=_EMA_AND_TIGHTER_STOP_SETTINGS,
            tighter_stop_triggered=True,
        )
        await insert_test_level(db, name="5m8EMA", price=6945.0)

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 23, 10, 0, 0)))

        # Price at 6949 = entry, EMA at 6945 (price above EMA = OK)
        # But stop_loss_points=0 means stop at entry → triggers
        result = await service.check_exits(ticker="MES", current_price=6949.0, time_context=tc)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "tighter_stop"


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
            exit_settings='{"stop_loss_points": 15.0}',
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
            exit_settings='{"stop_loss_points": 15.0}',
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
            exit_settings='{"stop_loss_points": 15.0}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )
        await insert_test_trade(
            db,
            status="open",
            entry_price=6955.0,
            exit_settings='{"stop_loss_points": 15.0}',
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
            exit_settings='{"stop_loss_points": 15.0}',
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
            exit_settings='{"stop_loss_points": 15.0}',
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
            exit_settings='{"stop_loss_points": 15.0}',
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
            exit_settings='{"stop_loss_points": 15.0}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 14, 0, 0)))

        # Price dropped 15 points below entry (stop_loss_points=15)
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
            exit_settings='{"stop_loss_points": 15.0}',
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


class TestEodCloseDefaultSafe:
    """
    Verify close_trades_at_end_of_rth defaults to False (safe).

    The default must be False (don't close) rather than True (force-close),
    so that any caller that forgets to pass the parameter doesn't accidentally
    close trades the user intended to keep open.
    """

    @pytest.mark.asyncio
    async def test_default_does_not_eod_close(self, db):
        """Without explicit close_trades_at_end_of_rth, trades stay open at EOD."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss_points": 15.0}',
            opened_at=datetime(2026, 1, 5, 10, 30, tzinfo=PT),
        )

        # 12:59 PT = EOD close time
        tc = TimeContext(ticker="MES", current_time=PT.localize(datetime(2026, 1, 5, 12, 59, 0)))

        # Call without close_trades_at_end_of_rth — should default to False
        result = await service.check_exits(
            ticker="MES",
            current_price=6960.0,
            time_context=tc,
        )

        # No EOD close — default is safe (False)
        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_explicit_true_still_closes(self, db):
        """Explicit close_trades_at_end_of_rth=True still closes at EOD."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        await insert_test_trade(
            db,
            status="open",
            entry_price=6950.0,
            exit_settings='{"stop_loss_points": 15.0}',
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
