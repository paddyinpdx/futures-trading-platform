"""
Tests for the daily loss circuit breaker in TradeMonitoringService.

Uses db fixture (testcontainers) — see test_circuit_breaker_integration.py for pattern.

The circuit breaker closes only LOSING open trades when combined daily P&L
(realized + unrealized) exceeds the configured daily_loss_limit.
Profitable trades are spared and continue with their normal exit logic.
It fires before all other exit checks (highest priority).

These tests focus on edge cases not covered by test_circuit_breaker_integration.py:
- CB skipped when limit is None
- CB skipped when no open trades
- CB preempts stop loss exit
- CB exit uses current price as exit_underlying
- CB spares profitable trades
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
from tests.unit.conftest import insert_backtest_run, insert_test_trade

PT = PT_TZ


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """Skip trade log writes — TradeLogRepository needs a pool, tests use a single connection."""
    enable_skip_mode()
    yield
    disable_skip_mode()


class TestCircuitBreakerCloseAll:
    """Tests for circuit breaker closing losing open trades (sparing profitable ones)."""

    @pytest.mark.asyncio
    async def test_cb_closes_losing_trades_when_combined_pnl_exceeds_limit(self, db):
        """Circuit breaker should close losing open trades when combined P&L exceeds limit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # Insert realized losses: -110pts * $5 = -$550
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-110.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Two open trades
        trade1_id = await insert_test_trade(
            db, status="open", entry_price=6000.0, backtest_run_id=bt_run_id
        )
        trade2_id = await insert_test_trade(
            db, status="open", entry_price=6010.0, backtest_run_id=bt_run_id
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,  # At entry for trade1, no extra unrealized
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        assert result.circuit_breaker_triggered is True
        assert len(result.exits) == 2
        assert all(e.reason == "daily_loss_circuit_breaker" for e in result.exits)
        assert {str(e.trade_id) for e in result.exits} == {trade1_id, trade2_id}

    @pytest.mark.asyncio
    async def test_cb_not_triggered_when_below_limit(self, db):
        """Circuit breaker should NOT trigger when combined P&L is above negative limit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # Small realized loss: -20pts * $5 = -$100
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-20.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )
        await insert_test_trade(db, status="open", entry_price=6000.0, backtest_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=5990.0,  # 10pts loss unrealized → -$50
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        # -$100 realized + -$50 unrealized = -$150 < -$500 limit
        assert result.circuit_breaker_triggered is False
        assert not any(e.reason == "daily_loss_circuit_breaker" for e in result.exits)

    @pytest.mark.asyncio
    async def test_cb_skipped_when_limit_is_none(self, db):
        """Circuit breaker should be skipped when daily_loss_limit is None."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # Huge realized loss — should be irrelevant since CB is disabled
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-500.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )
        await insert_test_trade(db, status="open", entry_price=6000.0, backtest_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=5990.0,
            time_context=tc,
            daily_loss_limit=None,  # Disabled
            backtest_run_id=bt_run_id,
        )

        assert result.circuit_breaker_triggered is False

    @pytest.mark.asyncio
    async def test_cb_skipped_when_no_open_trades(self, db):
        """Circuit breaker should be skipped when there are no open trades."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        # No trades at all
        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=5990.0,
            time_context=tc,
            daily_loss_limit=500.0,
        )

        assert result.circuit_breaker_triggered is False
        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_cb_preempts_other_exit_checks_for_losing_trades(self, db):
        """When CB fires, losing trades exit via CB, not their normal exit logic.

        Trade has stop_loss.initial=5 which would trigger at 5995.
        But CB also fires. CB should take priority for losing trades — exit reason
        should be 'daily_loss_circuit_breaker', not 'stop_loss'.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # Big realized loss to trigger CB
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-120.0,
            closed_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Open trade with tight stop loss (5pts from 6000 → triggers at 5995)
        await insert_test_trade(
            db,
            status="open",
            entry_price=6000.0,
            exit_settings='{"stop_loss": {"initial": 5}}',
            backtest_run_id=bt_run_id,
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=5980.0,  # Below both stop loss AND circuit breaker
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        # CB should have fired, not stop loss
        assert result.circuit_breaker_triggered is True
        assert len(result.exits) == 1
        assert result.exits[0].reason == "daily_loss_circuit_breaker"

    @pytest.mark.asyncio
    async def test_cb_spares_profitable_trades(self, db):
        """When CB fires, profitable trades should NOT be closed.

        Three open trades: one losing, one at breakeven, one profitable.
        CB should only close the losing and breakeven trades.
        The profitable trade continues with its normal exit logic.

        Realized: -$750 (150pts * $5). Unrealized: -$50 (losing) + $0 (be) + $250 (profit) = +$200.
        Combined: -$750 + $200 = -$550 > -$500 limit → CB fires.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # Realized losses: -150pts * $5 = -$750
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-150.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Losing trade: long at 6010, current=6000 → -10 pts unrealized
        losing_id = await insert_test_trade(
            db, status="open", entry_price=6010.0, backtest_run_id=bt_run_id
        )
        # Breakeven trade: long at 6000, current=6000 → 0 pts (treated as losing)
        breakeven_id = await insert_test_trade(
            db, status="open", entry_price=6000.0, backtest_run_id=bt_run_id
        )
        # Profitable trade: long at 5950, current=6000 → +50 pts unrealized ($250)
        profitable_id = await insert_test_trade(
            db, status="open", entry_price=5950.0, backtest_run_id=bt_run_id
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        assert result.circuit_breaker_triggered is True
        # Only losing + breakeven trades closed, profitable spared
        closed_ids = {str(e.trade_id) for e in result.exits}
        assert losing_id in closed_ids
        assert breakeven_id in closed_ids
        assert profitable_id not in closed_ids
        assert len(result.exits) == 2
        assert all(e.reason == "daily_loss_circuit_breaker" for e in result.exits)

    @pytest.mark.asyncio
    async def test_cb_spares_profitable_short_trade(self, db):
        """CB correctly identifies profitable SHORT trades and spares them.

        Short trade: entry 6050, current 6000 → +50 pts profit → spared.
        Long trade: entry 6010, current 6000 → -10 pts → closed.

        Realized: -$750 (150pts * $5). Unrealized: +$250 (short) + -$50 (long) = +$200.
        Combined: -$750 + $200 = -$550 > -$500 limit → CB fires.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # Realized losses: -150pts * $5 = -$750
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-150.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Profitable short: entry 6050, current 6000 → +50 pts
        short_id = await insert_test_trade(
            db,
            status="open",
            entry_price=6050.0,
            direction="short",
            backtest_run_id=bt_run_id,
        )
        # Losing long: entry 6010, current 6000 → -10 pts
        losing_id = await insert_test_trade(
            db, status="open", entry_price=6010.0, backtest_run_id=bt_run_id
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        assert result.circuit_breaker_triggered is True
        closed_ids = {str(e.trade_id) for e in result.exits}
        assert losing_id in closed_ids
        assert short_id not in closed_ids
        assert len(result.exits) == 1

    @pytest.mark.asyncio
    async def test_cb_includes_carryover_trade_pnl(self, db):
        """Carryover trade P&L (opened yesterday, closed today) is included in DLL.

        Carryover profit offsets today's losses, preventing CB from triggering.
        Without carryover: -$550 > -$500 → trigger. With carryover +$200: -$350 → no trigger.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # Carryover trade: opened yesterday, closed today, +40pts * $5 = +$200
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=40.0,
            opened_at=datetime(2026, 2, 9, 12, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Today's loss: -110pts * $5 = -$550
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-110.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Open trade to check exits on
        await insert_test_trade(db, status="open", entry_price=6000.0, backtest_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        # +$200 carryover + -$550 today = -$350, below $500 limit → NOT triggered
        assert result.circuit_breaker_triggered is False

    @pytest.mark.asyncio
    async def test_cb_cross_ticker_losses_trigger(self, db):
        """Cross-ticker losses are included in DLL calculation.

        MNQ loss + MES loss combined exceed the limit even though
        each ticker's loss alone is below the limit.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # MNQ loss: -150pts * $2 = -$300
        await insert_test_trade(
            db,
            ticker="MNQ",
            status="closed",
            pnl_points=-150.0,
            closed_at=datetime(2026, 2, 10, 8, 30, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # MES loss: -50pts * $5 = -$250
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-50.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Open MES trade
        await insert_test_trade(db, status="open", entry_price=6000.0, backtest_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        # -$300 (MNQ) + -$250 (MES) = -$550 > -$500 limit → triggered
        assert result.circuit_breaker_triggered is True
        assert len(result.exits) == 1
        assert result.exits[0].reason == "daily_loss_circuit_breaker"

    @pytest.mark.asyncio
    async def test_cb_uses_current_price_as_exit_underlying(self, db):
        """The exit_underlying should be the current market price when CB fires."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)
        bt_run_id = uuid4()
        await insert_backtest_run(db, bt_run_id)

        # Realized loss to trigger CB
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-120.0,
            closed_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )
        await insert_test_trade(db, status="open", entry_price=6000.0, backtest_run_id=bt_run_id)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=5970.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        assert result.circuit_breaker_triggered is True
        assert result.exits[0].exit_underlying == Decimal("5970.0")
