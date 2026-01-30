"""
Integration tests for pending order cancellation.

Tests the complete data flow for pending order lifecycle:
- EOD cancellation (exit_reason='eod_pending')
- FVGREV invalidation (exit_reason='invalidated')
- Manual cancellation (exit_reason='cancelled')
- get_pending_trades returning cancelled pending orders

Following CLAUDE-testing.md guidelines:
- Uses real database (db_pool fixture)
- Uses real config (system_config fixture)
- Verifies database state, not just return values
- Cleans up test data
"""

from decimal import Decimal
from uuid import uuid4

import pytest

from repositories import Repositories
from services.trading.trade_service import TradeService


class TestEODPendingCancellation:
    """Test close_all_eod cancels pending orders with exit_reason='eod_pending'."""

    @pytest.mark.asyncio
    async def test_eod_cancels_active_pending_order(self, db_pool, system_config):
        """
        EOD close should cancel pending orders with exit_reason='eod_pending'.

        Flow: pending order exists → close_all_eod() → status='closed', exit_reason='eod_pending'
        """
        pending_id = uuid4()

        try:
            # 1. Insert real pending order into database
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    status, trading_account, quantity
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                pending_id,
                "MES1",
                "long",
                Decimal("6050.00"),
                Decimal("6050.00"),
                "pending",
                "Test",
                1,
            )

            # 2. Use REAL TradeService
            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos
            service.trade_repo = repos.trades

            # 3. Call close_all_eod
            await service.close_all_eod(current_price=6000.0)

            # 4. Verify DATABASE state
            row = await db_pool.fetchrow(
                "SELECT status, exit_reason FROM trades WHERE id = $1",
                pending_id,
            )

            assert row is not None, "Pending order should still exist"
            assert row["status"] == "closed", "Status should be 'closed'"
            assert row["exit_reason"] == "eod_pending", (
                f"exit_reason should be 'eod_pending', got '{row['exit_reason']}'"
            )

        finally:
            # 5. Clean up
            await db_pool.execute("DELETE FROM trades WHERE id = $1", pending_id)

    @pytest.mark.asyncio
    async def test_eod_skips_already_cancelled_pending(self, db_pool, system_config):
        """
        EOD close should skip pending orders already cancelled (status='closed').
        """
        pending_id = uuid4()

        try:
            # Insert already-cancelled pending order
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    status, exit_reason, trading_account, quantity
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                """,
                pending_id,
                "MES1",
                "long",
                Decimal("6050.00"),
                Decimal("6050.00"),
                "closed",
                "cancelled",  # Already cancelled
                "Test",
                1,
            )

            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos
            service.trade_repo = repos.trades

            await service.close_all_eod(current_price=6000.0)

            # Verify exit_reason unchanged (still 'cancelled', not 'eod_pending')
            row = await db_pool.fetchrow(
                "SELECT exit_reason FROM trades WHERE id = $1",
                pending_id,
            )

            assert row["exit_reason"] == "cancelled", (
                "Already-cancelled order should keep original exit_reason"
            )

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", pending_id)

    @pytest.mark.asyncio
    async def test_eod_cancels_multiple_pending_orders(self, db_pool, system_config):
        """
        EOD close should cancel ALL active pending orders.
        """
        pending_ids = [uuid4(), uuid4(), uuid4()]

        try:
            # Insert multiple pending orders
            for i, pid in enumerate(pending_ids):
                await db_pool.execute(
                    """
                    INSERT INTO trades (
                        id, ticker, direction, entry_price, limit_price,
                        status, trading_account, quantity
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    """,
                    pid,
                    "MES1",
                    "long" if i % 2 == 0 else "short",
                    Decimal(str(6000 + i * 10)),
                    Decimal(str(6000 + i * 10)),
                    "pending",
                    "Test",
                    1,
                )

            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos
            service.trade_repo = repos.trades

            await service.close_all_eod(current_price=6000.0)

            # Verify ALL are cancelled with eod_pending
            for pid in pending_ids:
                row = await db_pool.fetchrow(
                    "SELECT status, exit_reason FROM trades WHERE id = $1",
                    pid,
                )
                assert row["status"] == "closed"
                assert row["exit_reason"] == "eod_pending"

        finally:
            for pid in pending_ids:
                await db_pool.execute("DELETE FROM trades WHERE id = $1", pid)


class TestFVGREVInvalidation:
    """Test FVGREV pending order invalidation via trigger_pending_orders."""

    @pytest.mark.asyncio
    async def test_bullish_invalidated_when_price_below_cancel_price(self, db_pool, system_config):
        """
        Bullish FVGREV pending order invalidates when price drops below cancel_pending_price.

        Flow: bullish pending with cancel_price=6000 → price drops to 5999
              → status='closed', exit_reason='invalidated'
        """
        pending_id = uuid4()

        try:
            # Insert bullish FVGREV pending order with cancel_pending_price
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    cancel_pending_price, status, trading_account, quantity, exit_settings
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                """,
                pending_id,
                "MES1",
                "long",
                Decimal("6010.00"),
                Decimal("6010.00"),
                Decimal("6000.00"),  # Pivot low - invalidate if broken
                "pending",
                "Test",
                1,
                "{}",
            )

            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos
            service.trade_repo = repos.trades

            # Price drops below cancel_pending_price
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=5999.0,
                time_context=None,
            )

            # Verify invalidation
            row = await db_pool.fetchrow(
                "SELECT status, exit_reason FROM trades WHERE id = $1",
                pending_id,
            )

            assert row["status"] == "closed", "Should be closed"
            assert row["exit_reason"] == "invalidated", (
                f"exit_reason should be 'invalidated', got '{row['exit_reason']}'"
            )

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", pending_id)

    @pytest.mark.asyncio
    async def test_bearish_invalidated_when_price_above_cancel_price(self, db_pool, system_config):
        """
        Bearish FVGREV pending order invalidates when price rises above cancel_pending_price.
        """
        pending_id = uuid4()

        try:
            # Insert bearish FVGREV pending order
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    cancel_pending_price, status, trading_account, quantity, exit_settings
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                """,
                pending_id,
                "MES1",
                "short",
                Decimal("5990.00"),
                Decimal("5990.00"),
                Decimal("6000.00"),  # Pivot high - invalidate if broken
                "pending",
                "Test",
                1,
                "{}",
            )

            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos
            service.trade_repo = repos.trades

            # Price rises above cancel_pending_price
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6001.0,
                time_context=None,
            )

            row = await db_pool.fetchrow(
                "SELECT status, exit_reason FROM trades WHERE id = $1",
                pending_id,
            )

            assert row["status"] == "closed"
            assert row["exit_reason"] == "invalidated"

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", pending_id)

    @pytest.mark.asyncio
    async def test_no_cancel_price_never_invalidates(self, db_pool, system_config):
        """
        Pending orders without cancel_pending_price should never be invalidated.

        Use a price that won't trigger the order (above limit for bullish).
        """
        pending_id = uuid4()

        try:
            # Insert pending order WITHOUT cancel_pending_price
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    status, trading_account, quantity, exit_settings
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                """,
                pending_id,
                "MES1",
                "long",
                Decimal("6050.00"),
                Decimal("6050.00"),  # No cancel_pending_price
                "pending",
                "Test",
                1,
                "{}",
            )

            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos
            service.trade_repo = repos.trades

            # Price ABOVE limit - won't trigger (bullish triggers when price <= limit)
            # And no cancel_pending_price means it can't be invalidated
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=7000.0,  # Above limit, won't trigger
                time_context=None,
            )

            row = await db_pool.fetchrow(
                "SELECT status, exit_reason FROM trades WHERE id = $1",
                pending_id,
            )

            # Should still be pending - not triggered, not invalidated
            assert row is not None, "Order should still exist"
            assert row["status"] == "pending", "Order should still be pending"
            assert row["exit_reason"] is None, (
                "Order without cancel_pending_price should not be invalidated"
            )

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", pending_id)


class TestManualCancellation:
    """Test manual cancellation via repository."""

    @pytest.mark.asyncio
    async def test_cancel_trade_sets_cancelled_reason(self, db_pool):
        """
        Repository cancel_trade() sets exit_reason='cancelled' by default.
        """
        pending_id = uuid4()

        try:
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    status, trading_account, quantity
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                pending_id,
                "MES1",
                "long",
                Decimal("6050.00"),
                Decimal("6050.00"),
                "pending",
                "Test",
                1,
            )

            repos = Repositories(db_pool)

            # Cancel with default reason
            await repos.trades.cancel_trade(pending_id)

            row = await db_pool.fetchrow(
                "SELECT status, exit_reason FROM trades WHERE id = $1",
                pending_id,
            )

            assert row["status"] == "closed"
            assert row["exit_reason"] == "cancelled"

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", pending_id)

    @pytest.mark.asyncio
    async def test_cancel_trade_with_custom_reason(self, db_pool):
        """
        Repository cancel_trade() accepts custom exit_reason.
        """
        pending_id = uuid4()

        try:
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    status, trading_account, quantity
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                pending_id,
                "MES1",
                "long",
                Decimal("6050.00"),
                Decimal("6050.00"),
                "pending",
                "Test",
                1,
            )

            repos = Repositories(db_pool)

            # Cancel with custom reason
            await repos.trades.cancel_trade(pending_id, exit_reason="eod_pending")

            row = await db_pool.fetchrow(
                "SELECT status, exit_reason FROM trades WHERE id = $1",
                pending_id,
            )

            assert row["status"] == "closed"
            assert row["exit_reason"] == "eod_pending"

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", pending_id)


class TestGetPendingTradesIncludesCancelled:
    """Test get_pending_trades returns cancelled pending orders."""

    @pytest.mark.asyncio
    async def test_returns_active_and_cancelled_pending_orders(self, db_pool):
        """
        get_pending_trades should return both active pending orders
        and cancelled pending orders (those with limit_price set).
        """
        active_id = uuid4()
        cancelled_id = uuid4()
        regular_closed_id = uuid4()

        try:
            # Active pending order
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    status, trading_account, quantity
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                active_id,
                "MES1",
                "long",
                Decimal("6050.00"),
                Decimal("6050.00"),
                "pending",
                "Test",
                1,
            )

            # Cancelled pending order (has limit_price, exit_reason in valid set)
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    status, exit_reason, trading_account, quantity
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                """,
                cancelled_id,
                "MES1",
                "short",
                Decimal("6100.00"),
                Decimal("6100.00"),
                "closed",
                "eod_pending",
                "Test",
                1,
            )

            # Regular closed trade (NO limit_price, exit_reason='target')
            # Should NOT be included
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price,
                    status, exit_reason, trading_account, quantity
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                regular_closed_id,
                "MES1",
                "long",
                Decimal("6000.00"),
                "closed",
                "target",  # Regular exit, not a cancelled pending order
                "Test",
                1,
            )

            repos = Repositories(db_pool)
            pending_trades = await repos.trades.get_pending_trades()

            # Find our test trades in results
            pending_ids = [str(t["id"]) for t in pending_trades]

            assert str(active_id) in pending_ids, "Active pending should be included"
            assert str(cancelled_id) in pending_ids, "Cancelled pending should be included"
            assert str(regular_closed_id) not in pending_ids, (
                "Regular closed trade should NOT be included"
            )

            # Verify exit_reason is returned correctly
            cancelled_trade = next(t for t in pending_trades if str(t["id"]) == str(cancelled_id))
            assert cancelled_trade["exit_reason"] == "eod_pending"

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", active_id)
            await db_pool.execute("DELETE FROM trades WHERE id = $1", cancelled_id)
            await db_pool.execute("DELETE FROM trades WHERE id = $1", regular_closed_id)

    @pytest.mark.asyncio
    async def test_excludes_cancelled_with_non_pending_exit_reasons(self, db_pool):
        """
        Closed trades with exit_reason NOT in ('cancelled', 'eod_pending', 'invalidated')
        should NOT be returned, even if they have limit_price set.
        """
        trade_id = uuid4()

        try:
            # Trade with limit_price but exit_reason='stop_loss'
            # This was a pending order that got triggered then stopped out
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, limit_price,
                    status, exit_reason, trading_account, quantity
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                """,
                trade_id,
                "MES1",
                "long",
                Decimal("6050.00"),
                Decimal("6050.00"),  # Has limit_price
                "closed",
                "stop_loss",  # Not a pending cancellation reason
                "Test",
                1,
            )

            repos = Repositories(db_pool)
            pending_trades = await repos.trades.get_pending_trades()

            pending_ids = [str(t["id"]) for t in pending_trades]

            assert str(trade_id) not in pending_ids, (
                "Closed trade with exit_reason='stop_loss' should not be in pending trades"
            )

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)


class TestExitReasonValues:
    """Test all valid exit_reason values for cancelled pending orders."""

    @pytest.mark.asyncio
    async def test_all_valid_exit_reasons_included(self, db_pool):
        """
        All valid pending cancellation exit_reasons should be returned by get_pending_trades:
        - 'cancelled' (manual)
        - 'eod_pending' (market close)
        - 'invalidated' (FVGREV pivot broken)
        """
        cancelled_id = uuid4()
        eod_id = uuid4()
        invalidated_id = uuid4()

        try:
            # Create one of each type
            for trade_id, reason in [
                (cancelled_id, "cancelled"),
                (eod_id, "eod_pending"),
                (invalidated_id, "invalidated"),
            ]:
                await db_pool.execute(
                    """
                    INSERT INTO trades (
                        id, ticker, direction, entry_price, limit_price,
                        status, exit_reason, trading_account, quantity
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                    """,
                    trade_id,
                    "MES1",
                    "long",
                    Decimal("6050.00"),
                    Decimal("6050.00"),
                    "closed",
                    reason,
                    "Test",
                    1,
                )

            repos = Repositories(db_pool)
            pending_trades = await repos.trades.get_pending_trades()

            pending_ids = [str(t["id"]) for t in pending_trades]

            assert str(cancelled_id) in pending_ids, "'cancelled' should be included"
            assert str(eod_id) in pending_ids, "'eod_pending' should be included"
            assert str(invalidated_id) in pending_ids, "'invalidated' should be included"

            # Verify exit_reasons are correct
            for trade in pending_trades:
                if str(trade["id"]) == str(cancelled_id):
                    assert trade["exit_reason"] == "cancelled"
                elif str(trade["id"]) == str(eod_id):
                    assert trade["exit_reason"] == "eod_pending"
                elif str(trade["id"]) == str(invalidated_id):
                    assert trade["exit_reason"] == "invalidated"

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", cancelled_id)
            await db_pool.execute("DELETE FROM trades WHERE id = $1", eod_id)
            await db_pool.execute("DELETE FROM trades WHERE id = $1", invalidated_id)
