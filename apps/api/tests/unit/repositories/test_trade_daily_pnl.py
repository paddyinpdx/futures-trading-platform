"""
Unit tests for TradeRepository.get_daily_realized_pnl().

Tests the method that sums realized P&L for closed trades,
used by the daily loss circuit breaker.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from constants.market import PT_TZ
from domain.types import TradeCloseInput, TradeCreateInput
from repositories.trades import (
    TradeRepository,
    disable_backtest_trade_cache,
    enable_backtest_trade_cache,
)


PT = PT_TZ


@pytest.fixture(autouse=True)
def cleanup_cache():
    """Ensure cache is disabled before and after each test."""
    disable_backtest_trade_cache()
    yield
    disable_backtest_trade_cache()


async def _create_and_close_trade(
    repo: TradeRepository,
    pnl_dollars: float,
    closed_at: datetime | None = None,
    backtest_run_id=None,
) -> None:
    """Helper: create a trade and close it with given P&L."""
    trade_data: TradeCreateInput = {
        "ticker": "MES",
        "trading_account": "Test",
        "direction": "long",
        "entry_price": Decimal("6000.00"),
        "exit_settings": {"stop_loss": {"initial": 10.0}},
        "backtest_run_id": backtest_run_id,
    }
    if closed_at:
        trade_data["opened_at"] = closed_at - timedelta(hours=1)
    trade = await repo.create_trade(trade_data)

    # Convert dollars to points: pnl_points = pnl_dollars / (multiplier * quantity)
    # MES multiplier = 5, quantity = 1
    pnl_points = pnl_dollars / (5 * 1)
    close_data: TradeCloseInput = {
        "exit_price": Decimal("6010.00") if pnl_dollars >= 0 else Decimal("5990.00"),
        "pnl_points": Decimal(str(pnl_points)),
    }
    if closed_at:
        close_data["closed_at"] = closed_at
    await repo.close_trade(trade["id"], close_data)


class TestGetDailyRealizedPnl:
    """Tests for get_daily_realized_pnl via DB."""

    @pytest.mark.asyncio
    async def test_returns_zero_when_no_closed_trades(self, db):
        """Returns 0.0 when there are no closed trades."""
        repo = TradeRepository(db)
        today_start = datetime.now(PT).replace(hour=0, minute=0, second=0, microsecond=0)
        result = await repo.get_daily_realized_pnl(today_start)
        assert result == 0.0

    @pytest.mark.asyncio
    async def test_sums_negative_pnl(self, db):
        """Correctly sums negative P&L from multiple losing trades."""
        repo = TradeRepository(db)
        now = datetime.now(PT)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        await _create_and_close_trade(repo, pnl_dollars=-150.0)
        await _create_and_close_trade(repo, pnl_dollars=-250.0)

        result = await repo.get_daily_realized_pnl(today_start)
        assert result == pytest.approx(-400.0)

    @pytest.mark.asyncio
    async def test_sums_mixed_pnl(self, db):
        """Correctly sums mixed winning and losing trades."""
        repo = TradeRepository(db)
        now = datetime.now(PT)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        await _create_and_close_trade(repo, pnl_dollars=200.0)
        await _create_and_close_trade(repo, pnl_dollars=-600.0)

        result = await repo.get_daily_realized_pnl(today_start)
        assert result == pytest.approx(-400.0)

    @pytest.mark.asyncio
    async def test_filters_by_today_start(self, db):
        """Only includes trades closed on or after today_start."""
        repo = TradeRepository(db)
        now = datetime.now(PT)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Trade closed yesterday (should be excluded) - use explicit closed_at
        yesterday = today_start - timedelta(hours=1)
        await _create_and_close_trade(repo, pnl_dollars=-500.0, closed_at=yesterday)

        # Trade closed today (should be included)
        await _create_and_close_trade(repo, pnl_dollars=-100.0)

        result = await repo.get_daily_realized_pnl(today_start)
        assert result == pytest.approx(-100.0)

    @pytest.mark.asyncio
    async def test_filters_by_backtest_run_id(self, db):
        """Filters trades by backtest_run_id when provided."""
        repo = TradeRepository(db)

        # Need to create a trading profile and backtest_run for FK constraints
        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO trading_profiles (name, settings, is_active, is_system)
            VALUES ('TEST', '{"position":{"ticker":"MES","quantity":1},"qualification":{"alert_types":{"rev":true}},"management":{"max_open_contracts_rth":3,"exit_settings":{"stop_loss":{"initial":10}}}}'::jsonb, false, false)
            """
        )
        await db.execute(
            """
            INSERT INTO backtest_runs (id, profile_name, date_range_start, date_range_end, status, config_snapshot)
            VALUES ($1, 'TEST', NOW(), NOW(), 'completed', '{}')
            """,
            run_id,
        )

        now = datetime.now(PT)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Trade from this backtest run
        await _create_and_close_trade(repo, pnl_dollars=-300.0, backtest_run_id=run_id)

        # Trade without backtest (live)
        await _create_and_close_trade(repo, pnl_dollars=-200.0)

        # Query for backtest run only
        result = await repo.get_daily_realized_pnl(today_start, backtest_run_id=run_id)
        assert result == pytest.approx(-300.0)

        # Query for live only (no backtest_run_id)
        result_live = await repo.get_daily_realized_pnl(today_start)
        assert result_live == pytest.approx(-200.0)


class TestGetDailyRealizedPnlCache:
    """Tests for get_daily_realized_pnl with backtest cache enabled."""

    @pytest.mark.asyncio
    async def test_uses_cache_when_enabled(self, db):
        """When cache is enabled, reads from cache instead of DB."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        now = datetime.now(PT)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Create and close trades (goes through cache via write-through)
        await _create_and_close_trade(repo, pnl_dollars=-150.0)
        await _create_and_close_trade(repo, pnl_dollars=-250.0)

        result = await repo.get_daily_realized_pnl(today_start)
        assert result == pytest.approx(-400.0)

    @pytest.mark.asyncio
    async def test_cache_excludes_open_trades(self, db):
        """Cache only sums closed trades, not open ones."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        now = datetime.now(PT)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Close one trade
        await _create_and_close_trade(repo, pnl_dollars=-200.0)

        # Create an open trade (not closed yet)
        await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "exit_settings": {"stop_loss": {"initial": 10.0}},
            }
        )

        result = await repo.get_daily_realized_pnl(today_start)
        assert result == pytest.approx(-200.0)

    @pytest.mark.asyncio
    async def test_cache_returns_zero_when_empty(self, db):
        """Cache returns 0.0 when no closed trades exist."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        now = datetime.now(PT)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        result = await repo.get_daily_realized_pnl(today_start)
        assert result == 0.0

    @pytest.mark.asyncio
    async def test_opened_after_excludes_carryover_trades(self, db):
        """opened_after excludes trades opened before today (carryover trades).

        This prevents carryover trade P&L from artificially buffering the
        daily loss circuit breaker calculation.
        """
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        now = datetime.now(PT)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Carryover trade: opened yesterday, closed today (should be excluded with opened_after)
        # closed_at=today_start+30min → helper sets opened_at=closed_at-1h → 30min before today_start
        carryover_close = today_start + timedelta(minutes=30)
        await _create_and_close_trade(repo, pnl_dollars=500.0, closed_at=carryover_close)

        # Today's trade: opened and closed today (should be included)
        await _create_and_close_trade(repo, pnl_dollars=-300.0)

        # Without opened_after: includes carryover (+500 - 300 = +200)
        result_all = await repo.get_daily_realized_pnl(today_start)
        assert result_all == pytest.approx(200.0)

        # With opened_after: excludes carryover (only -300)
        result_today_only = await repo.get_daily_realized_pnl(today_start, opened_after=today_start)
        assert result_today_only == pytest.approx(-300.0)
