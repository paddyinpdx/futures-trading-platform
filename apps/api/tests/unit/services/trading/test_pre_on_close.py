"""
Tests for the pre-ON window behavior (management.close_trades_before_on_session).

Verifies TradeMonitoringService.check_exits:
  - [13:00, 14:15) PT: best-effort tighter_stop decision to pull stop to entry
  - [14:15, 15:00) PT: force-close exit for all open trades
  - Disabled setting: neither behavior fires
  - Friday flat remains independent at 13:55 PT

Note: check_exits returns decisions; it does not mutate the DB. Tests assert
on result.exits and result.tighter_stop_triggers, not on stop_price in DB.
"""

from datetime import datetime
from uuid import uuid4

import pytest

from context import TimeContext
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_monitoring_service import TradeMonitoringService
from tests.unit.conftest import PT, insert_backtest_run, insert_test_trade


# Tuesday — non-Friday so Friday-flat doesn't mask the pre-ON path.
TRADING_DAY = datetime(2026, 3, 3).date()
OPENED_AT = datetime(2026, 3, 3, 10, 0, tzinfo=PT)


def _exit_settings(stop_price: float) -> str:
    return f'{{"stop_loss": {{"price": {stop_price}}}}}'


async def _new_trade(
    db,
    *,
    bt_run_id,
    ticker: str = "MES",
    entry_price: float = 6000.0,
    stop_price: float = 5970.0,
    direction: str = "long",
) -> str:
    return await insert_test_trade(
        db,
        ticker=ticker,
        direction=direction,
        entry_price=entry_price,
        backtest_run_id=bt_run_id,
        exit_settings=_exit_settings(stop_price),
        opened_at=OPENED_AT,
    )


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


# =============================================================================
# Forced flat at 14:15 PT
# =============================================================================


class TestPreOnForcedFlat:
    @pytest.mark.asyncio
    async def test_flat_fires_at_1415_when_enabled(self, db):
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        trade_id = await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 14, 15, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert len(result.exits) == 1
        assert str(result.exits[0].trade_id) == trade_id
        assert result.exits[0].reason == "pre_on_flat"

    @pytest.mark.asyncio
    async def test_flat_closes_trade_even_at_loss(self, db):
        """Force flat closes regardless of P&L — including losers."""
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        trade_id = await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 14, 15, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=5985.0,  # loser
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert len(result.exits) == 1
        assert str(result.exits[0].trade_id) == trade_id
        assert result.exits[0].reason == "pre_on_flat"

    @pytest.mark.asyncio
    async def test_no_flat_when_disabled(self, db):
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 14, 15, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=False,
            backtest_run_id=bt_run_id,
        )
        assert result.exits == []

    @pytest.mark.asyncio
    async def test_no_flat_before_1415(self, db):
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 14, 14, 59, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert result.exits == []

    @pytest.mark.asyncio
    async def test_no_flat_after_1500_session_boundary(self, db):
        """After 15:00 PT we're in the ON session — pre-ON flat no longer fires."""
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 15, 0, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert result.exits == []


# =============================================================================
# BE move decisions between 13:00 and 14:15
# =============================================================================


class TestPreOnBEMove:
    @pytest.mark.asyncio
    async def test_mes_be_move_at_buffer_produces_tighter_stop(self, db):
        """MES: at +5 pts of profit, a tighter_stop decision is emitted at entry."""
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        trade_id = await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 13, 30, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6005.0,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert len(result.tighter_stop_triggers) == 1
        t_id, new_stop, level = result.tighter_stop_triggers[0]
        assert str(t_id) == trade_id
        assert new_stop == pytest.approx(6000.0)
        assert level == "pre_on_be"

    @pytest.mark.asyncio
    async def test_mes_below_buffer_does_not_emit_tighter_stop(self, db):
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 13, 30, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6004.99,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert result.tighter_stop_triggers == []

    @pytest.mark.asyncio
    async def test_mnq_buffer_is_twelve_and_a_half(self, db):
        """MNQ buffer scales 2.5x. +12pt → no move; +12.5pt → move."""
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        await _new_trade(
            db,
            bt_run_id=bt_run_id,
            ticker="MNQ",
            entry_price=22_000.0,
            stop_price=21_950.0,
        )

        tc = TimeContext(ticker="MNQ", current_time=datetime(2026, 3, 3, 13, 30, tzinfo=PT))
        result_below = await service.check_exits(
            ticker="MNQ",
            current_price=22_012.0,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert result_below.tighter_stop_triggers == []

        result_at = await service.check_exits(
            ticker="MNQ",
            current_price=22_012.5,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert len(result_at.tighter_stop_triggers) == 1
        assert result_at.tighter_stop_triggers[0][1] == pytest.approx(22_000.0)

    @pytest.mark.asyncio
    async def test_be_move_disabled_when_setting_off(self, db):
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 13, 30, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=False,
            backtest_run_id=bt_run_id,
        )
        assert result.tighter_stop_triggers == []

    @pytest.mark.asyncio
    async def test_be_move_does_not_loosen_already_tighter_stop(self, db):
        """Existing stop already at/above entry → no BE move."""
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        await _new_trade(db, bt_run_id=bt_run_id, stop_price=6005.0)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 13, 30, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert result.tighter_stop_triggers == []

    @pytest.mark.asyncio
    async def test_no_be_move_outside_window(self, db):
        """At 12:59 PT (before window start), no BE move."""
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        await _new_trade(db, bt_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 12, 59, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=6020.0,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert result.tighter_stop_triggers == []

    @pytest.mark.asyncio
    async def test_be_move_short_side(self, db):
        """Short trade in profit below entry → tighter_stop decision to entry."""
        service = TradeMonitoringService(db, SystemConfig())
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id, date=TRADING_DAY)
        trade_id = await _new_trade(
            db,
            bt_run_id=bt_run_id,
            direction="short",
            stop_price=6030.0,
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 3, 3, 13, 30, tzinfo=PT))
        result = await service.check_exits(
            ticker="MES",
            current_price=5995.0,
            time_context=tc,
            close_trades_before_on_session=True,
            backtest_run_id=bt_run_id,
        )
        assert len(result.tighter_stop_triggers) == 1
        t_id, new_stop, level = result.tighter_stop_triggers[0]
        assert str(t_id) == trade_id
        assert new_stop == pytest.approx(6000.0)
        assert level == "pre_on_be"
