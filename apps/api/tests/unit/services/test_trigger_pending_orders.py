"""
Unit tests for trigger_pending_orders direction handling.

Uses db fixture (testcontainers) — real PostgreSQL for pending trade
storage and retrieval. Only true externals mocked: _create_trade
(complex trade creation), event bus (pub/sub infrastructure).

Tests cover:
- Long limit orders trigger when price drops to/below limit
- Short limit orders trigger when price rises to/above limit
- Orders not triggered when price moves in wrong direction
- Edge cases: no pending, multiple pending, limit vs entry price
- Broker-aware branches (LMT queued at IBKR vs Keryx-side trigger)
"""

from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest

from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService
from tests.unit.conftest import insert_test_trade

_CONFIG = SystemConfig()


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """Skip trade log writes — TradeLogRepository needs a pool, tests use a single connection."""
    enable_skip_mode()
    yield
    disable_skip_mode()


# =============================================================================
# Tests: Bullish Limit Orders
# =============================================================================


class TestBullishLimitOrders:
    """Test bullish limit order triggering behavior."""

    @pytest.mark.asyncio
    async def test_bullish_limit_triggers_when_price_drops_to_limit(self, db):
        """Bullish limit should trigger when price drops to limit price."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new", "status": "open"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6945.0, time_context=None
            )

        service._create_trade.assert_called_once()

        # Pending trade should be deleted from DB
        row = await db.fetchval("SELECT COUNT(*) FROM keryx_trades WHERE status = 'pending'")
        assert row == 0

    @pytest.mark.asyncio
    async def test_bullish_limit_triggers_when_price_drops_below_limit(self, db):
        """Bullish limit should trigger when price drops BELOW limit (gap down)."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6940.0, time_context=None
            )

        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_bullish_limit_not_triggered_when_price_above_limit(self, db):
        """Bullish limit should NOT trigger when price is above limit."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()

        await service.trigger_pending_orders(ticker="MES", current_price=6950.0, time_context=None)

        service._create_trade.assert_not_called()

        # Pending trade should still exist
        row = await db.fetchval("SELECT COUNT(*) FROM keryx_trades WHERE status = 'pending'")
        assert row == 1


# =============================================================================
# Tests: Bearish Limit Orders
# =============================================================================


class TestBearishLimitOrders:
    """Test bearish limit order triggering behavior."""

    @pytest.mark.asyncio
    async def test_bearish_limit_triggers_when_price_rises_to_limit(self, db):
        """Bearish limit should trigger when price rises to limit price."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="short",
            entry_price=6950.0,
            limit_price=6955.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6955.0, time_context=None
            )

        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_bearish_limit_triggers_when_price_rises_above_limit(self, db):
        """Bearish limit should trigger when price rises ABOVE limit (gap up)."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="short",
            entry_price=6950.0,
            limit_price=6955.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6960.0, time_context=None
            )

        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_bearish_limit_not_triggered_when_price_below_limit(self, db):
        """Bearish limit should NOT trigger when price is below limit."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="short",
            entry_price=6950.0,
            limit_price=6955.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()

        await service.trigger_pending_orders(ticker="MES", current_price=6950.0, time_context=None)

        service._create_trade.assert_not_called()


# =============================================================================
# Tests: Direction Values (DB stores long/short, service handles both aliases)
# =============================================================================


class TestDirectionValues:
    """Test that canonical direction values (long/short) trigger correctly."""

    @pytest.mark.asyncio
    async def test_long_triggers_on_price_drop(self, db):
        """'long' pending order should trigger when price drops to limit."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6945.0, time_context=None
            )

        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_short_triggers_on_price_rise(self, db):
        """'short' pending order should trigger when price rises to limit."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="short",
            entry_price=6950.0,
            limit_price=6955.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6955.0, time_context=None
            )

        service._create_trade.assert_called_once()


# =============================================================================
# Tests: Edge Cases
# =============================================================================


class TestPendingOrderEdgeCases:
    """Test edge cases for pending order triggering."""

    @pytest.mark.asyncio
    async def test_no_pending_orders_does_nothing(self, db):
        """No pending orders should exit early with no actions."""
        service = TradeService(db, _CONFIG)
        service._create_trade = AsyncMock()

        await service.trigger_pending_orders(ticker="MES", current_price=6950.0, time_context=None)

        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_multiple_pending_orders(self, db):
        """Multiple pending orders should all be evaluated independently."""
        service = TradeService(db, _CONFIG)

        # Bullish limit at 6945 — price at 6940 triggers
        await insert_test_trade(
            db,
            direction="long",
            limit_price=6945.0,
            entry_price=6950.0,
            status="pending",
            exit_settings="{}",
        )
        # Bearish limit at 6960 — price at 6940 does NOT trigger
        await insert_test_trade(
            db,
            direction="short",
            limit_price=6960.0,
            entry_price=6950.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6940.0, time_context=None
            )

        # Only bullish should trigger
        assert service._create_trade.call_count == 1

        # Bearish pending should still exist
        row = await db.fetchval("SELECT COUNT(*) FROM keryx_trades WHERE status = 'pending'")
        assert row == 1

    @pytest.mark.asyncio
    async def test_uses_limit_price_not_entry_price(self, db):
        """Trigger decision should use limit_price, not entry_price."""
        service = TradeService(db, _CONFIG)

        # Entry at 6950, limit much lower at 6930
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6930.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        # Price at 6940 — below entry but above limit (6930)
        await service.trigger_pending_orders(ticker="MES", current_price=6940.0, time_context=None)

        # Should NOT trigger because limit is 6930, not 6950
        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_passes_limit_price_to_create_trade(self, db):
        """Triggered pending order passes limit_price as entry_limit_price to _create_trade."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6945.0, time_context=None
            )

        service._create_trade.assert_called_once()
        call_kwargs = service._create_trade.call_args[1]
        assert call_kwargs["entry_limit_price"] == 6945.0

    @pytest.mark.asyncio
    async def test_passes_pending_quantity_to_create_trade(self, db):
        """Triggered pending order forwards stored quantity as quantity_override.

        Reproduces the bug where the modal-set quantity (e.g. 3 of profile's 4)
        was dropped on trigger and the broker order used the profile default.
        """
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6945.0,
            status="pending",
            quantity=3,
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6945.0, time_context=None
            )

        service._create_trade.assert_called_once()
        call_kwargs = service._create_trade.call_args[1]
        assert call_kwargs["quantity_override"] == 3

    @pytest.mark.asyncio
    async def test_no_limit_price_skips_trigger(self, db):
        """Pending row without a broker LMT (limit_price NULL) is skipped.

        Previously the loop fell back to ``entry_price`` and ran the trigger
        anyway — a tautology for MKT-entry trades whose entry_price was the
        very price that satisfied the alert condition. The 2026-05-26
        orphan-trade incident hung on that fallback: a freshly-placed
        MKT-entry trade landed in 'pending' for the bind window, and the
        next price tick deleted it. The fix: a NULL limit_price means
        ``trigger_pending_orders`` has nothing to evaluate — let
        ``on_entry_fill`` promote MKT entries instead.
        """
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6945.0, time_context=None
            )

        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_fallback_to_entry_price_when_limit_missing(self, db):
        """No silent ``entry_price`` fallback for the trigger comparison.

        Same root cause as ``test_no_limit_price_skips_trigger`` — pinned
        as its own test because the fallback behavior was previously
        explicit in a separate test (now flipped). Keeps the "no
        entry_price fallback" invariant documented even if someone
        merges the cases later.
        """
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6945.0, time_context=None
            )

        service._create_trade.assert_not_called()


# =============================================================================
# Tests: Broker-aware branches (post-#2: pending → IBKR LMTs)
# =============================================================================


class TestBrokerAwareBranches:
    """When the LMT lives at IBKR (ibkr_entry_order_id set), Keryx must NOT
    delete-and-recreate on price hit — the broker drives the fill via the
    fill listener. Invalidation and expiration must cancel the parent at the
    broker before marking the row terminal so we don't leave a live LMT
    against a row Keryx has given up on.
    """

    @pytest.mark.asyncio
    async def test_trigger_skipped_when_ibkr_entry_order_id_set(self, db):
        """Live mode: row has ibkr_entry_order_id → broker drives the fill, Keryx skips."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6945.0,
            limit_price=6945.0,
            status="pending",
            exit_settings='{"stop_loss": {"price": 6900.0}}',
            ibkr_entry_order_id=555,
        )

        service._create_trade = AsyncMock()

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6940.0, time_context=None
            )

        service._create_trade.assert_not_called()

        row = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "pending"

    @pytest.mark.asyncio
    async def test_trigger_runs_when_no_ibkr_entry_order_id(self, db):
        """Backtest path regression: no ibkr_entry_order_id → delete-and-recreate runs."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6945.0,
            limit_price=6945.0,
            status="pending",
            exit_settings='{"stop_loss": {"price": 6900.0}}',
        )

        service._create_trade = AsyncMock(return_value={"id": "new", "status": "open"})

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6940.0, time_context=None
            )

        service._create_trade.assert_called_once()
