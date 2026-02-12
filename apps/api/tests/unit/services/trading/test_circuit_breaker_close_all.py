"""
Tests for the daily loss circuit breaker in TradeMonitoringService.

The circuit breaker CLOSES ALL open trades when combined daily P&L
(realized + unrealized) exceeds the configured daily_loss_limit.
It fires before all other exit checks (highest priority).
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytz
import pytest

from context import TimeContext
from domain.types import TradeRow
from services.trading.trade_monitoring_service import TradeMonitoringService


PT = pytz.timezone("America/Los_Angeles")
UTC = pytz.UTC


def _make_system_config():
    """Create a mock system config."""
    config = MagicMock()
    config.timezone = "America/Los_Angeles"
    config.market_close = "13:00"
    return config


def _make_trade(
    trade_id: UUID | None = None,
    direction: str = "long",
    entry_price: float = 6000.0,
    ticker: str = "MES1",
) -> TradeRow:
    """Create a trade dict matching the TradeRow shape."""
    return TradeRow(
        id=trade_id or uuid4(),
        ticker=ticker,
        direction=direction,
        entry_price=Decimal(str(entry_price)),
        quantity=1,
        remaining_quantity=1,
        initial_quantity=1,
        status="open",
        opened_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        exit_settings=None,
        breakeven_triggered=False,
        peak_pnl_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        live=False,
        runner_breakeven_triggered=False,
    )


class TestCircuitBreakerCloseAll:
    """Tests for circuit breaker closing all open trades."""

    @pytest.mark.asyncio
    async def test_cb_closes_all_trades_when_combined_pnl_exceeds_limit(self):
        """Circuit breaker should close ALL open trades when combined P&L exceeds limit."""
        db_pool = MagicMock()
        config = _make_system_config()
        service = TradeMonitoringService(db_pool, config)

        trade1 = _make_trade()
        trade2 = _make_trade()
        backtest_run_id = uuid4()

        # Mock repos
        service.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade1, trade2])
        service.repos.trades.get_daily_realized_pnl = AsyncMock(return_value=-300.0)
        service.repos.trades.get_daily_combined_pnl = AsyncMock(return_value=-550.0)

        tc = TimeContext(ticker="MES1", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES1",
            current_price=5970.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=backtest_run_id,
        )

        assert result.circuit_breaker_triggered is True
        assert len(result.exits) == 2
        assert all(e.reason == "daily_loss_circuit_breaker" for e in result.exits)
        assert {e.trade_id for e in result.exits} == {trade1["id"], trade2["id"]}

    @pytest.mark.asyncio
    async def test_cb_not_triggered_when_below_limit(self):
        """Circuit breaker should NOT trigger when combined P&L is above negative limit."""
        db_pool = MagicMock()
        config = _make_system_config()
        service = TradeMonitoringService(db_pool, config)

        trade1 = _make_trade()
        backtest_run_id = uuid4()

        service.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade1])
        service.repos.trades.get_daily_realized_pnl = AsyncMock(return_value=-100.0)
        service.repos.trades.get_daily_combined_pnl = AsyncMock(return_value=-200.0)

        tc = TimeContext(ticker="MES1", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES1",
            current_price=5990.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=backtest_run_id,
        )

        assert result.circuit_breaker_triggered is False
        # No CB exits (may have other exits from per-trade logic)
        assert not any(e.reason == "daily_loss_circuit_breaker" for e in result.exits)

    @pytest.mark.asyncio
    async def test_cb_skipped_when_limit_is_none(self):
        """Circuit breaker should be skipped when daily_loss_limit is None."""
        db_pool = MagicMock()
        config = _make_system_config()
        service = TradeMonitoringService(db_pool, config)

        trade1 = _make_trade()

        service.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade1])
        # These should NOT be called when limit is None
        service.repos.trades.get_daily_realized_pnl = AsyncMock()
        service.repos.trades.get_daily_combined_pnl = AsyncMock()

        tc = TimeContext(ticker="MES1", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES1",
            current_price=5990.0,
            time_context=tc,
            daily_loss_limit=None,  # Disabled
        )

        assert result.circuit_breaker_triggered is False
        service.repos.trades.get_daily_combined_pnl.assert_not_called()

    @pytest.mark.asyncio
    async def test_cb_skipped_when_no_open_trades(self):
        """Circuit breaker should be skipped when there are no open trades."""
        db_pool = MagicMock()
        config = _make_system_config()
        service = TradeMonitoringService(db_pool, config)

        service.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[])
        service.repos.trades.get_daily_combined_pnl = AsyncMock()

        tc = TimeContext(ticker="MES1", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES1",
            current_price=5990.0,
            time_context=tc,
            daily_loss_limit=500.0,
        )

        assert result.circuit_breaker_triggered is False
        assert len(result.exits) == 0
        service.repos.trades.get_daily_combined_pnl.assert_not_called()

    @pytest.mark.asyncio
    async def test_cb_preempts_other_exit_checks(self):
        """When CB fires, it should preempt ALL other exit checks (stop loss, trailing, etc.)."""
        db_pool = MagicMock()
        config = _make_system_config()
        service = TradeMonitoringService(db_pool, config)

        # Create a trade with exit_settings that would trigger a stop loss
        trade1 = _make_trade(entry_price=6000.0)
        trade1["exit_settings"] = {
            "stop_loss_points": 5,  # Would trigger at 5995
        }
        backtest_run_id = uuid4()

        service.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade1])
        service.repos.trades.get_daily_realized_pnl = AsyncMock(return_value=-400.0)
        service.repos.trades.get_daily_combined_pnl = AsyncMock(return_value=-600.0)

        tc = TimeContext(ticker="MES1", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES1",
            current_price=5980.0,  # Below stop loss AND circuit breaker
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=backtest_run_id,
        )

        # CB should have fired, not stop loss
        assert result.circuit_breaker_triggered is True
        assert len(result.exits) == 1
        assert result.exits[0].reason == "daily_loss_circuit_breaker"

    @pytest.mark.asyncio
    async def test_cb_result_flag_set(self):
        """The circuit_breaker_triggered flag should be set on the result."""
        db_pool = MagicMock()
        config = _make_system_config()
        service = TradeMonitoringService(db_pool, config)

        trade1 = _make_trade()
        backtest_run_id = uuid4()

        service.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade1])
        service.repos.trades.get_daily_realized_pnl = AsyncMock(return_value=-500.0)
        service.repos.trades.get_daily_combined_pnl = AsyncMock(return_value=-600.0)

        tc = TimeContext(ticker="MES1", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES1",
            current_price=5970.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=backtest_run_id,
        )

        assert result.circuit_breaker_triggered is True
        # Should use current price as exit price
        assert result.exits[0].exit_underlying == Decimal("5970.0")
