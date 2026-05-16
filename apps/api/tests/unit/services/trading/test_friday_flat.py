"""
Tests for the Friday flat rule: always go flat before the weekend.

Verifies that check_exits() triggers a close for open trades on Friday at 13:55 PT,
independent of close_trades_before_on_session setting.
"""

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from constants.market import PT_TZ
from context import TimeContext
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_monitoring_service import TradeMonitoringService


PT = PT_TZ


async def _insert_backtest_run(db, run_id) -> None:
    await db.execute(
        """
        INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
        VALUES ($1, '{}', $2, $2)
        """,
        run_id,
        datetime(2026, 3, 6).date(),
    )


async def _insert_trade(
    db,
    *,
    opened_at: datetime,
    backtest_run_id,
    ticker: str = "MES",
    entry_price: float = 6000.0,
) -> str:
    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account,
            status, opened_at, backtest_run_id, exit_settings
        ) VALUES ($1, $2, 'long', $3, 'Test', 'open', $4, $5, $6)
        """,
        trade_id,
        ticker,
        Decimal(str(entry_price)),
        opened_at,
        backtest_run_id,
        '{"stop_loss": {"price": 5900}}',
    )
    return str(trade_id)


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


class TestFridayFlat:
    """Friday flat rule fires at 13:55 PT regardless of close_trades_before_on_session."""

    @pytest.mark.asyncio
    async def test_friday_close_fires_with_eod_disabled(self, db):
        """Trade open on Friday 13:55 PT should close even when EOD close is off."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        # Trade opened at 13:13 PT on Friday Mar 6 2026
        open_trade_id = await _insert_trade(
            db,
            opened_at=datetime(2026, 3, 6, 13, 13, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Check exits at 13:55 PT Friday — close_trades_before_on_session=False
        tc = TimeContext(
            ticker="MES",
            current_time=datetime(2026, 3, 6, 13, 55, tzinfo=PT),
        )
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=False,
            backtest_run_id=bt_run_id,
        )

        assert len(result.exits) == 1
        assert str(result.exits[0].trade_id) == open_trade_id

    @pytest.mark.asyncio
    async def test_friday_close_does_not_fire_before_1355(self, db):
        """Trade open on Friday before 13:55 PT should NOT trigger Friday flat."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        await _insert_trade(
            db,
            opened_at=datetime(2026, 3, 6, 10, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Check exits at 13:00 PT Friday — before Friday flat time
        tc = TimeContext(
            ticker="MES",
            current_time=datetime(2026, 3, 6, 13, 0, tzinfo=PT),
        )
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=False,
            backtest_run_id=bt_run_id,
        )

        assert result.exits == []

    @pytest.mark.asyncio
    async def test_friday_close_does_not_fire_on_thursday(self, db):
        """Thursday at 13:55 PT should NOT trigger Friday flat."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        # Mar 5 2026 is a Thursday
        await _insert_trade(
            db,
            opened_at=datetime(2026, 3, 5, 10, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        tc = TimeContext(
            ticker="MES",
            current_time=datetime(2026, 3, 5, 13, 55, tzinfo=PT),
        )
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=False,
            backtest_run_id=bt_run_id,
        )

        assert result.exits == []

    @pytest.mark.asyncio
    async def test_friday_close_with_utc_timestamp(self, db):
        """Friday flat should work when current_time is in UTC (backtester path)."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        await _insert_trade(
            db,
            opened_at=datetime(2026, 3, 6, 13, 13, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # 21:55 UTC = 13:55 PST on Friday Mar 6
        import pytz

        tc = TimeContext(
            ticker="MES",
            current_time=datetime(2026, 3, 6, 21, 55, tzinfo=pytz.UTC),
        )
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=False,
            backtest_run_id=bt_run_id,
        )

        assert len(result.exits) == 1

    @pytest.mark.asyncio
    async def test_friday_close_disabled_by_go_flat_friday_false(self, db):
        """When go_flat_friday=False, Friday 13:55 PT should NOT trigger a close."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        await _insert_trade(
            db,
            opened_at=datetime(2026, 3, 6, 13, 13, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        tc = TimeContext(
            ticker="MES",
            current_time=datetime(2026, 3, 6, 13, 55, tzinfo=PT),
        )
        result = await service.check_exits(
            ticker="MES",
            current_price=6010.0,
            time_context=tc,
            close_trades_before_on_session=False,
            go_flat_friday=False,
            backtest_run_id=bt_run_id,
        )

        assert result.exits == []
