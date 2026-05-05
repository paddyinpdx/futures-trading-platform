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
- FVGREV invalidation via fvgrev_invalid_price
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
        row = await db.fetchval("SELECT COUNT(*) FROM trades WHERE status = 'pending'")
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
        row = await db.fetchval("SELECT COUNT(*) FROM trades WHERE status = 'pending'")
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
        row = await db.fetchval("SELECT COUNT(*) FROM trades WHERE status = 'pending'")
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
    async def test_no_limit_price_passes_none(self, db):
        """Pending order without limit_price passes entry_limit_price=None."""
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

        service._create_trade.assert_called_once()
        call_kwargs = service._create_trade.call_args[1]
        # No limit_price column → falls back to entry_price for trigger,
        # but entry_limit_price should be None (no limit order for broker)
        assert call_kwargs["entry_limit_price"] is None

    @pytest.mark.asyncio
    async def test_fallback_to_entry_price_when_no_limit(self, db):
        """Should fallback to entry_price when limit_price is NULL."""
        service = TradeService(db, _CONFIG)

        # No limit_price → falls back to entry_price (6945)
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

        service._create_trade.assert_called_once()


# =============================================================================
# Tests: FVGREV Invalidation
# =============================================================================


class TestFVGREVInvalidation:
    """Test FVGREV pending order invalidation when fvgrev_invalid_price is violated."""

    @pytest.mark.asyncio
    async def test_bullish_invalidated_when_price_drops_below_cancel_price(self, db):
        """Bullish FVGREV should invalidate when price drops below fvgrev_invalid_price."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6010.0,
            limit_price=6010.0,
            fvgrev_invalid_price=6000.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()

        await service.trigger_pending_orders(ticker="MES", current_price=5999.0, time_context=None)

        # Should invalidate, NOT trigger
        service._create_trade.assert_not_called()

        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "invalidated"

    @pytest.mark.asyncio
    async def test_bullish_not_invalidated_when_price_above_cancel_price(self, db):
        """Bullish FVGREV should NOT invalidate when price is above fvgrev_invalid_price."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6010.0,
            limit_price=6010.0,
            fvgrev_invalid_price=6000.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()

        # Price well above both cancel and limit — no trigger, no invalidation
        await service.trigger_pending_orders(ticker="MES", current_price=6100.0, time_context=None)

        service._create_trade.assert_not_called()

        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "pending"

    @pytest.mark.asyncio
    async def test_bearish_invalidated_when_price_rises_above_cancel_price(self, db):
        """Bearish FVGREV should invalidate when price rises above fvgrev_invalid_price."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="short",
            entry_price=5990.0,
            limit_price=5990.0,
            fvgrev_invalid_price=6000.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()

        await service.trigger_pending_orders(ticker="MES", current_price=6001.0, time_context=None)

        service._create_trade.assert_not_called()

        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "invalidated"

    @pytest.mark.asyncio
    async def test_bearish_not_invalidated_when_price_below_cancel_price(self, db):
        """Bearish FVGREV should NOT invalidate when price is below fvgrev_invalid_price."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="short",
            entry_price=5990.0,
            limit_price=5990.0,
            fvgrev_invalid_price=6000.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()

        await service.trigger_pending_orders(ticker="MES", current_price=5900.0, time_context=None)

        service._create_trade.assert_not_called()

        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "pending"

    @pytest.mark.asyncio
    async def test_no_cancel_price_never_invalidates(self, db):
        """Pending orders without fvgrev_invalid_price should never be invalidated."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6945.0,
            limit_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()

        # Price well above limit — won't trigger, and no fvgrev_invalid_price
        await service.trigger_pending_orders(ticker="MES", current_price=7000.0, time_context=None)

        service._create_trade.assert_not_called()

        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "pending"

    @pytest.mark.asyncio
    async def test_invalidation_takes_priority_over_triggering(self, db):
        """If both invalidation and trigger conditions met, invalidation wins."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6010.0,
            limit_price=6005.0,
            fvgrev_invalid_price=6000.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()

        # Price at 5998 — below both limit (6005) AND cancel (6000)
        await service.trigger_pending_orders(ticker="MES", current_price=5998.0, time_context=None)

        # Should invalidate, NOT trigger
        service._create_trade.assert_not_called()

        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "invalidated"


# =============================================================================
# Tests: Broker-aware branches (post-#2: pending → IBKR LMTs)
# =============================================================================


class TestBrokerAwareBranches:
    """When the LMT lives at IBKR (entry_order_id set), Keryx must NOT
    delete-and-recreate on price hit — the broker drives the fill via the
    fill listener. Invalidation and expiration must cancel the parent at the
    broker before marking the row terminal so we don't leave a live LMT
    against a row Keryx has given up on.
    """

    @pytest.mark.asyncio
    async def test_trigger_skipped_when_entry_order_id_set(self, db):
        """Live mode: row has entry_order_id → broker drives the fill, Keryx skips."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6945.0,
            limit_price=6945.0,
            status="pending",
            exit_settings='{"stop_loss": {"price": 6900.0}}',
            entry_order_id="555",
        )

        service._create_trade = AsyncMock()

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6940.0, time_context=None
            )

        service._create_trade.assert_not_called()

        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "pending"

    @pytest.mark.asyncio
    async def test_trigger_runs_when_no_entry_order_id(self, db):
        """Backtest path regression: no entry_order_id → delete-and-recreate runs."""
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

    @pytest.mark.asyncio
    async def test_invalidation_cancels_broker_when_entry_order_id_set(self, db):
        """fvgrev_invalid violation while LMT working → bracket.request_close called."""
        service = TradeService(db, _CONFIG)
        bracket = AsyncMock()
        bracket.request_close = AsyncMock(return_value=True)
        service.bracket = bracket  # type: ignore[assignment]

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6010.0,
            limit_price=6005.0,
            fvgrev_invalid_price=6000.0,
            status="pending",
            exit_settings='{"stop_loss": {"price": 5950.0}}',
            entry_order_id="777",
        )

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=5998.0, time_context=None
            )

        bracket.request_close.assert_awaited_once()
        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "invalidated"

    @pytest.mark.asyncio
    async def test_invalidation_marks_row_even_if_broker_cancel_raises(self, db):
        """If bracket.request_close raises, the row still gets marked invalidated.
        Losing the row to silence would be worse than an orphan LMT — the
        reconciler will pick up the LMT on the next sweep.
        """
        service = TradeService(db, _CONFIG)
        bracket = AsyncMock()
        bracket.request_close = AsyncMock(side_effect=RuntimeError("broker offline"))
        service.bracket = bracket  # type: ignore[assignment]

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6010.0,
            limit_price=6005.0,
            fvgrev_invalid_price=6000.0,
            status="pending",
            exit_settings='{"stop_loss": {"price": 5950.0}}',
            entry_order_id="777",
        )

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=5998.0, time_context=None
            )

        bracket.request_close.assert_awaited_once()
        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "invalidated"
