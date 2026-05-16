"""
Integration tests for the daily loss circuit breaker using real DB (testcontainers).

These tests verify the full DB-to-decision path: real SQL queries, real P&L
calculations, and real circuit breaker logic. Complements the unit tests in
test_circuit_breaker_close_all.py which use mocks for boundary-condition testing.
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
TEST_DATE = datetime(2026, 2, 10).date()


async def _insert_backtest_run(db, run_id) -> None:
    """Insert a minimal backtest_runs row to satisfy FK constraints."""
    await db.execute(
        """
        INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
        VALUES ($1, '{}', $2, $2)
        """,
        run_id,
        TEST_DATE,
    )


async def _insert_trade(
    db,
    *,
    ticker: str = "MES",
    direction: str = "long",
    entry_price: float = 6000.0,
    status: str = "open",
    pnl_points: float | None = None,
    closed_at: datetime | None = None,
    opened_at: datetime | None = None,
    backtest_run_id=None,
) -> str:
    """Insert a trade into the real test DB and return its UUID string."""
    trade_id = uuid4()
    if opened_at is None:
        opened_at = datetime(2026, 2, 10, 7, 30, tzinfo=PT)

    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account,
            status, pnl_points, closed_at, opened_at, backtest_run_id,
            exit_settings
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
        """,
        trade_id,
        ticker,
        direction,
        Decimal(str(entry_price)),
        "Test",
        status,
        Decimal(str(pnl_points)) if pnl_points is not None else None,
        closed_at,
        opened_at,
        backtest_run_id,
        '{"stop_loss": {"price": 5900}}',
    )
    return str(trade_id)


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """Skip trade log writes — TradeLogRepository needs a pool, tests use a single connection."""
    enable_skip_mode()
    yield
    disable_skip_mode()


class TestCircuitBreakerIntegration:
    """Integration tests verifying circuit breaker with real DB queries."""

    @pytest.mark.asyncio
    async def test_cb_triggers_with_real_realized_pnl(self, db):
        """Circuit breaker fires when real DB realized losses exceed the limit.

        Inserts closed trades with losses, then checks that the circuit breaker
        correctly calculates combined P&L from actual database rows.
        """
        config = SystemConfig()
        # TradeMonitoringService expects a pool but Repositories accepts either
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        # Insert closed trades with realized losses (total: -$600)
        await _insert_trade(
            db,
            status="closed",
            entry_price=6000.0,
            pnl_points=-70.0,
            closed_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )
        await _insert_trade(
            db,
            status="closed",
            entry_price=6000.0,
            pnl_points=-50.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Insert one open trade (no additional unrealized loss at current price = entry)
        open_trade_id = await _insert_trade(
            db,
            status="open",
            entry_price=6000.0,
            backtest_run_id=bt_run_id,
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,  # At entry — no unrealized P&L
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        # -$600 realized exceeds -$500 limit → CB should fire
        assert result.circuit_breaker_triggered is True
        assert len(result.exits) == 1
        assert result.exits[0].reason == "daily_loss_circuit_breaker"
        assert str(result.exits[0].trade_id) == open_trade_id

    @pytest.mark.asyncio
    async def test_cb_does_not_trigger_below_limit(self, db):
        """Circuit breaker should NOT fire when real DB P&L is below the limit."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        # Insert modest loss ($200 < $500 limit)
        await _insert_trade(
            db,
            status="closed",
            entry_price=6000.0,
            pnl_points=-40.0,
            closed_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Open trade at entry price
        await _insert_trade(
            db,
            status="open",
            entry_price=6000.0,
            backtest_run_id=bt_run_id,
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        assert result.circuit_breaker_triggered is False
        assert not any(e.reason == "daily_loss_circuit_breaker" for e in result.exits)

    @pytest.mark.asyncio
    async def test_cb_includes_unrealized_in_combined_pnl(self, db):
        """Unrealized losses on open trades push combined P&L past the limit.

        Realized P&L alone (-$300) is below the $500 limit, but the open trade's
        unrealized loss (-$250 at current price) pushes combined to -$550.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        # Insert closed trade with moderate loss
        await _insert_trade(
            db,
            status="closed",
            entry_price=6000.0,
            pnl_points=-60.0,
            closed_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Open long trade at 6000 — at current_price=5950, unrealized = -$250
        # (MES multiplier = 5, qty = 1, so 50 points * 5 = $250)
        await _insert_trade(
            db,
            status="open",
            entry_price=6000.0,
            direction="long",
            backtest_run_id=bt_run_id,
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=5950.0,  # 50 pts below entry → -$250 unrealized
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        # -$300 realized + -$250 unrealized = -$550, exceeds -$500 limit
        assert result.circuit_breaker_triggered is True

    @pytest.mark.asyncio
    async def test_cb_closes_all_losing_open_trades(self, db):
        """When CB fires, all losing/breakeven open trades should have exit decisions."""
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        # Large realized loss to trigger CB
        await _insert_trade(
            db,
            status="closed",
            entry_price=6000.0,
            pnl_points=-120.0,
            closed_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Three open trades
        ids = []
        for _ in range(3):
            tid = await _insert_trade(
                db, status="open", entry_price=6000.0, backtest_run_id=bt_run_id
            )
            ids.append(tid)

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        assert result.circuit_breaker_triggered is True
        assert len(result.exits) == 3
        exit_trade_ids = {str(e.trade_id) for e in result.exits}
        assert exit_trade_ids == set(ids)
        assert all(e.reason == "daily_loss_circuit_breaker" for e in result.exits)

    @pytest.mark.asyncio
    async def test_cb_includes_carryover_trade_pnl(self, db):
        """Carryover trades (opened yesterday, closed today) are included in DLL.

        A carryover profit should offset today's losses. Without carryover,
        -$600 exceeds $500 limit. With +$150 carryover, combined is -$450 → no trigger.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        # Carryover trade: opened yesterday, closed today, +30pts * $5 = +$150
        await _insert_trade(
            db,
            status="closed",
            pnl_points=30.0,
            opened_at=datetime(2026, 2, 9, 12, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Today's losses: -120pts * $5 = -$600
        await _insert_trade(
            db,
            status="closed",
            pnl_points=-120.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        await _insert_trade(
            db,
            status="open",
            entry_price=6000.0,
            backtest_run_id=bt_run_id,
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        # +$150 carryover + -$600 today = -$450, below $500 limit → NOT triggered
        assert result.circuit_breaker_triggered is False

    @pytest.mark.asyncio
    async def test_cb_cross_ticker_losses_included(self, db):
        """Cross-ticker losses are included in DLL calculation.

        MNQ and MES losses combined should trigger the circuit breaker
        even though each ticker alone is below the limit.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        bt_run_id = uuid4()
        await _insert_backtest_run(db, bt_run_id)

        # MNQ loss: -150pts * $2 = -$300
        await _insert_trade(
            db,
            ticker="MNQ",
            status="closed",
            pnl_points=-150.0,
            closed_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # MES loss: -50pts * $5 = -$250
        await _insert_trade(
            db,
            status="closed",
            pnl_points=-50.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            backtest_run_id=bt_run_id,
        )

        # Open MES trade
        await _insert_trade(
            db,
            status="open",
            entry_price=6000.0,
            backtest_run_id=bt_run_id,
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=bt_run_id,
        )

        # -$300 (MNQ) + -$250 (MES) = -$550 > $500 limit → triggered
        assert result.circuit_breaker_triggered is True
        assert len(result.exits) == 1
        assert result.exits[0].reason == "daily_loss_circuit_breaker"

    @pytest.mark.asyncio
    async def test_cb_isolates_backtest_runs(self, db):
        """Losses from a different backtest run should NOT trigger the CB.

        Verifies the SQL WHERE clause correctly filters by backtest_run_id.
        """
        config = SystemConfig()
        service = TradeMonitoringService(db, config)

        run_a = uuid4()
        run_b = uuid4()
        await _insert_backtest_run(db, run_a)
        await _insert_backtest_run(db, run_b)

        # Large loss in run_a
        await _insert_trade(
            db,
            status="closed",
            entry_price=6000.0,
            pnl_points=-160.0,
            closed_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            backtest_run_id=run_a,
        )

        # Open trade in run_b (separate run — should not see run_a's losses)
        await _insert_trade(
            db,
            status="open",
            entry_price=6000.0,
            backtest_run_id=run_b,
        )

        tc = TimeContext(ticker="MES", current_time=datetime(2026, 2, 10, 10, 30, tzinfo=PT))

        result = await service.check_exits(
            ticker="MES",
            current_price=6000.0,
            time_context=tc,
            daily_loss_limit=500.0,
            backtest_run_id=run_b,
        )

        # run_b has no realized losses — CB should not fire
        assert result.circuit_breaker_triggered is False
