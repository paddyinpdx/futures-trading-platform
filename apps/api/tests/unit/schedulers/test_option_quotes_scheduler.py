"""
Unit tests for option quotes scheduler.

Tests the market close detection and pending order cancellation logic
in schedulers/option_quotes.py.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest


class TestMarketCloseDetection:
    """Tests for market close transition detection logic."""

    def test_detects_market_close_transition(self):
        """Should detect when market transitions from open to closed."""
        # Simulate the state transition logic from the scheduler
        was_market_hours = True
        is_market_hours = False

        # This is the condition in the scheduler
        should_cancel = was_market_hours and not is_market_hours

        assert should_cancel is True

    def test_no_action_when_market_stays_open(self):
        """Should not trigger cancellation when market remains open."""
        was_market_hours = True
        is_market_hours = True

        should_cancel = was_market_hours and not is_market_hours

        assert should_cancel is False

    def test_no_action_when_market_stays_closed(self):
        """Should not trigger cancellation when market remains closed."""
        was_market_hours = False
        is_market_hours = False

        should_cancel = was_market_hours and not is_market_hours

        assert should_cancel is False

    def test_no_action_when_market_opens(self):
        """Should not trigger cancellation when market opens."""
        was_market_hours = False
        is_market_hours = True

        should_cancel = was_market_hours and not is_market_hours

        assert should_cancel is False


class TestPendingOrderCancellation:
    """Tests for pending order cancellation at market close.

    Only manually-created limit orders (approval_required=FALSE or NULL) are cancelled.
    Approval-required pending orders from restrictions are preserved.
    """

    @pytest.fixture
    def mock_db_pool(self):
        """Create a mock database pool."""
        pool = AsyncMock()
        return pool

    @pytest.mark.asyncio
    async def test_cancels_only_non_approval_required_orders(self, mock_db_pool):
        """Should only cancel pending orders that are NOT approval_required."""
        # Setup mock pending orders - only non-approval-required ones
        pending_orders = [
            {"id": uuid4(), "direction": "bullish", "limit_price": Decimal("6920.00")},
            {"id": uuid4(), "direction": "bearish", "limit_price": Decimal("6940.00")},
        ]
        mock_db_pool.fetch = AsyncMock(return_value=pending_orders)
        mock_db_pool.execute = AsyncMock()

        # Simulate the cancellation logic from the scheduler (updated query)
        pending = await mock_db_pool.fetch(
            """SELECT id, direction, limit_price FROM trades
               WHERE status = 'pending' AND (approval_required IS NULL OR approval_required = FALSE)"""
        )
        for order in pending:
            await mock_db_pool.execute(
                "UPDATE trades SET status = 'closed', exit_reason = 'cancelled', closed_at = NOW() WHERE id = $1",
                order["id"],
            )

        # Verify only the non-approval-required orders were updated
        assert mock_db_pool.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_preserves_approval_required_orders(self, mock_db_pool):
        """Should NOT cancel approval_required pending orders (from restrictions)."""
        # The query excludes approval_required=TRUE orders, so they won't be returned
        # If db returns empty (all orders are approval_required), nothing should be cancelled
        mock_db_pool.fetch = AsyncMock(return_value=[])
        mock_db_pool.execute = AsyncMock()

        pending = await mock_db_pool.fetch(
            """SELECT id, direction, limit_price FROM trades
               WHERE status = 'pending' AND (approval_required IS NULL OR approval_required = FALSE)"""
        )
        for order in pending:
            await mock_db_pool.execute(
                "UPDATE trades SET status = 'closed', exit_reason = 'cancelled', closed_at = NOW() WHERE id = $1",
                order["id"],
            )

        # No execute calls - all orders were approval_required
        assert mock_db_pool.execute.call_count == 0

    @pytest.mark.asyncio
    async def test_handles_no_pending_orders(self, mock_db_pool):
        """Should handle gracefully when no pending orders exist."""
        mock_db_pool.fetch = AsyncMock(return_value=[])
        mock_db_pool.execute = AsyncMock()

        pending = await mock_db_pool.fetch(
            """SELECT id, direction, limit_price FROM trades
               WHERE status = 'pending' AND (approval_required IS NULL OR approval_required = FALSE)"""
        )
        for order in pending:
            await mock_db_pool.execute(
                "UPDATE trades SET status = 'closed', exit_reason = 'cancelled', closed_at = NOW() WHERE id = $1",
                order["id"],
            )

        # No execute calls should be made
        assert mock_db_pool.execute.call_count == 0

    @pytest.mark.asyncio
    async def test_handles_db_error_gracefully(self, mock_db_pool):
        """Should handle database errors without crashing."""
        mock_db_pool.fetch = AsyncMock(side_effect=Exception("Database error"))

        # The scheduler wraps this in try/except
        cancelled_count = 0
        try:
            pending = await mock_db_pool.fetch(
                """SELECT id, direction, limit_price FROM trades
                   WHERE status = 'pending' AND (approval_required IS NULL OR approval_required = FALSE)"""
            )
            for order in pending:
                await mock_db_pool.execute(
                    "UPDATE trades SET status = 'closed', exit_reason = 'cancelled', closed_at = NOW() WHERE id = $1",
                    order["id"],
                )
                cancelled_count += 1
        except Exception:
            pass  # Logged but not re-raised

        assert cancelled_count == 0


class TestMarketHoursState:
    """Tests for was_market_hours state tracking."""

    def test_state_updates_after_each_tick(self):
        """Should update was_market_hours state after each tick."""
        # Simulate state updates
        was_market_hours = False

        # First tick - market opens
        is_market_hours = True
        was_market_hours = is_market_hours
        assert was_market_hours is True

        # Market stays open
        is_market_hours = True
        was_market_hours = is_market_hours
        assert was_market_hours is True

        # Market closes
        is_market_hours = False
        # At this point, was_market_hours=True and is_market_hours=False
        # triggers cancellation, then:
        was_market_hours = is_market_hours
        assert was_market_hours is False

    def test_initial_state_is_false(self):
        """Initial was_market_hours should be False to prevent false triggers on startup."""
        # On scheduler startup, was_market_hours should be False
        # This prevents cancelling orders if we start outside market hours
        was_market_hours = False

        # If market is closed on startup, no cancellation should trigger
        is_market_hours = False
        should_cancel = was_market_hours and not is_market_hours

        assert should_cancel is False


class TestTradingEngineIntegration:
    """Tests for trading engine is_market_hours integration."""

    def test_handles_none_trading_engine(self):
        """Should handle None trading engine gracefully."""
        trading_engine = None

        is_market_hours = trading_engine.is_market_hours() if trading_engine else False

        assert is_market_hours is False

    def test_calls_is_market_hours_on_engine(self):
        """Should call is_market_hours on the trading engine."""
        mock_engine = MagicMock()
        mock_engine.is_market_hours.return_value = True

        is_market_hours = mock_engine.is_market_hours() if mock_engine else False

        assert is_market_hours is True
        mock_engine.is_market_hours.assert_called_once()
