"""
Unit tests for trigger_pending_orders direction handling.

Tests cover:
- Bullish limit orders trigger when price drops
- Bearish limit orders trigger when price rises
- Orders not triggered when price moves in wrong direction
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    return MagicMock()


@pytest.fixture
def mock_system_config():
    """Create mock system config."""
    from schemas.system_config import AccountConfig, SystemConfig

    return SystemConfig(
        accounts=[AccountConfig(name="Test", type="demo", default_ticker="MES1")],
        active_account="Test",
    )


@pytest.fixture
def mock_repos():
    """Create mock repositories."""
    repos = MagicMock()

    # Mock trades repository
    repos.trades = AsyncMock()
    repos.trades.get_pending_trades_by_ticker = AsyncMock(return_value=[])
    repos.trades.delete_pending_trade = AsyncMock()

    # Mock trade_logs repository
    repos.trade_logs = AsyncMock()
    repos.trade_logs.insert = AsyncMock(return_value=uuid4())

    return repos


@pytest.fixture
def bullish_pending_trade():
    """Create a bullish pending limit order."""
    return {
        "id": uuid4(),
        "ticker": "MES1",
        "direction": "bullish",
        "entry_price": Decimal("6950.00"),
        "limit_price": Decimal("6945.00"),  # Buy limit below market
        "quantity": 2,
        "status": "pending",
        "exit_settings": {},
        "trade_alert_qualification_id": uuid4(),
        "alert_id": uuid4(),
    }


@pytest.fixture
def bearish_pending_trade():
    """Create a bearish pending limit order."""
    return {
        "id": uuid4(),
        "ticker": "MES1",
        "direction": "bearish",
        "entry_price": Decimal("6950.00"),
        "limit_price": Decimal("6955.00"),  # Sell limit above market
        "quantity": 2,
        "status": "pending",
        "exit_settings": {},
        "trade_alert_qualification_id": uuid4(),
        "alert_id": uuid4(),
    }


# =============================================================================
# Tests: Bullish Limit Orders
# =============================================================================


class TestBullishLimitOrders:
    """Test bullish limit order triggering behavior."""

    @pytest.mark.asyncio
    async def test_bullish_limit_triggers_when_price_drops_to_limit(
        self, mock_db_pool, mock_system_config, mock_repos, bullish_pending_trade
    ):
        """Bullish limit should trigger when price drops to limit price."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bullish_pending_trade]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        # Mock _create_trade to capture the call
        opened_trade = {"id": uuid4(), "status": "open"}
        service._create_trade = AsyncMock(return_value=opened_trade)

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            # Price drops to limit (6945)
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6945.0,
                time_context=None,
            )

        # Should have deleted pending and opened trade
        mock_repos.trades.delete_pending_trade.assert_called_once()
        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_bullish_limit_triggers_when_price_drops_below_limit(
        self, mock_db_pool, mock_system_config, mock_repos, bullish_pending_trade
    ):
        """Bullish limit should trigger when price drops BELOW limit (gap down)."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bullish_pending_trade]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock(return_value={})

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()

            # Price gaps below limit (6940 < 6945)
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6940.0,
                time_context=None,
            )

        # Should trigger
        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_bullish_limit_not_triggered_when_price_above_limit(
        self, mock_db_pool, mock_system_config, mock_repos, bullish_pending_trade
    ):
        """Bullish limit should NOT trigger when price is above limit."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bullish_pending_trade]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        # Price above limit (6950 > 6945)
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=6950.0,
            time_context=None,
        )

        # Should NOT trigger
        service._create_trade.assert_not_called()
        mock_repos.trades.delete_pending_trade.assert_not_called()


# =============================================================================
# Tests: Bearish Limit Orders
# =============================================================================


class TestBearishLimitOrders:
    """Test bearish limit order triggering behavior."""

    @pytest.mark.asyncio
    async def test_bearish_limit_triggers_when_price_rises_to_limit(
        self, mock_db_pool, mock_system_config, mock_repos, bearish_pending_trade
    ):
        """Bearish limit should trigger when price rises to limit price."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bearish_pending_trade]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock(return_value={})

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()

            # Price rises to limit (6955)
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6955.0,
                time_context=None,
            )

        # Should trigger
        mock_repos.trades.delete_pending_trade.assert_called_once()
        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_bearish_limit_triggers_when_price_rises_above_limit(
        self, mock_db_pool, mock_system_config, mock_repos, bearish_pending_trade
    ):
        """Bearish limit should trigger when price rises ABOVE limit (gap up)."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bearish_pending_trade]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock(return_value={})

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()

            # Price gaps above limit (6960 > 6955)
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6960.0,
                time_context=None,
            )

        # Should trigger
        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_bearish_limit_not_triggered_when_price_below_limit(
        self, mock_db_pool, mock_system_config, mock_repos, bearish_pending_trade
    ):
        """Bearish limit should NOT trigger when price is below limit."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bearish_pending_trade]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        # Price below limit (6950 < 6955)
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=6950.0,
            time_context=None,
        )

        # Should NOT trigger
        service._create_trade.assert_not_called()


# =============================================================================
# Tests: Direction Aliases
# =============================================================================


class TestDirectionAliases:
    """Test that direction aliases (long/short) work correctly."""

    @pytest.fixture
    def long_pending_trade(self):
        """Pending trade with 'long' direction."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",  # Alias for bullish
            "entry_price": Decimal("6950.00"),
            "limit_price": Decimal("6945.00"),
            "quantity": 2,
            "status": "pending",
            "exit_settings": {},
        }

    @pytest.fixture
    def short_pending_trade(self):
        """Pending trade with 'short' direction."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "short",  # Alias for bearish
            "entry_price": Decimal("6950.00"),
            "limit_price": Decimal("6955.00"),
            "quantity": 2,
            "status": "pending",
            "exit_settings": {},
        }

    @pytest.mark.asyncio
    async def test_long_triggers_like_bullish(
        self, mock_db_pool, mock_system_config, mock_repos, long_pending_trade
    ):
        """'long' direction should behave like 'bullish'."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [long_pending_trade]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock(return_value={})

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()

            # Price drops to limit
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6945.0,
                time_context=None,
            )

        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_short_triggers_like_bearish(
        self, mock_db_pool, mock_system_config, mock_repos, short_pending_trade
    ):
        """'short' direction should behave like 'bearish'."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [short_pending_trade]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock(return_value={})

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()

            # Price rises to limit
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6955.0,
                time_context=None,
            )

        service._create_trade.assert_called_once()


# =============================================================================
# Tests: Edge Cases
# =============================================================================


class TestPendingOrderEdgeCases:
    """Test edge cases for pending order triggering."""

    @pytest.mark.asyncio
    async def test_no_pending_orders_does_nothing(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """No pending orders should exit early with no actions."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = []

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=6950.0,
            time_context=None,
        )

        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_multiple_pending_orders(self, mock_db_pool, mock_system_config, mock_repos):
        """Multiple pending orders should all be evaluated."""
        pending1 = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "bullish",
            "limit_price": Decimal("6945.00"),
            "status": "pending",
            "exit_settings": {},
        }
        pending2 = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "bearish",
            "limit_price": Decimal("6960.00"),
            "status": "pending",
            "exit_settings": {},
        }
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [pending1, pending2]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock(return_value={})

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()

            # Price at 6940 - triggers bullish (below 6945), not bearish (below 6960)
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6940.0,
                time_context=None,
            )

        # Only bullish should trigger
        assert service._create_trade.call_count == 1
        assert mock_repos.trades.delete_pending_trade.call_count == 1

    @pytest.mark.asyncio
    async def test_uses_limit_price_not_entry_price(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Trigger decision should use limit_price, not entry_price."""
        pending = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "bullish",
            "entry_price": Decimal("6950.00"),  # Original entry
            "limit_price": Decimal("6930.00"),  # Limit is lower
            "status": "pending",
            "exit_settings": {},
        }
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [pending]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock(return_value={})

        # Price at 6940 - above entry (6950) but above limit (6930)
        # Should NOT trigger because price > limit
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=6940.0,
            time_context=None,
        )

        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_fallback_to_entry_price_when_no_limit(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Should fallback to entry_price when limit_price is missing."""
        pending = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "bullish",
            "entry_price": Decimal("6945.00"),
            # No limit_price field
            "status": "pending",
            "exit_settings": {},
        }
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [pending]

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock(return_value={})

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()

            # Price at entry price
            await service.trigger_pending_orders(
                ticker="MES1",
                current_price=6945.0,
                time_context=None,
            )

        # Should trigger using entry_price as limit
        service._create_trade.assert_called_once()


# =============================================================================
# Tests: FVGREV Invalidation
# =============================================================================


class TestFVGREVInvalidation:
    """Test FVGREV pending order invalidation when cancel_pending_price is violated."""

    @pytest.fixture
    def bullish_fvgrev_pending(self):
        """Bullish FVGREV pending order with cancel_pending_price."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "bullish",
            "entry_price": Decimal("6010.00"),
            "limit_price": Decimal("6010.00"),
            "cancel_pending_price": Decimal("6000.00"),  # Pivot low - invalidate if broken
            "quantity": 2,
            "status": "pending",
            "exit_settings": {},
        }

    @pytest.fixture
    def bearish_fvgrev_pending(self):
        """Bearish FVGREV pending order with cancel_pending_price."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "bearish",
            "entry_price": Decimal("5990.00"),
            "limit_price": Decimal("5990.00"),
            "cancel_pending_price": Decimal("6000.00"),  # Pivot high - invalidate if broken
            "quantity": 2,
            "status": "pending",
            "exit_settings": {},
        }

    @pytest.mark.asyncio
    async def test_bullish_invalidated_when_price_drops_below_cancel_price(
        self, mock_db_pool, mock_system_config, mock_repos, bullish_fvgrev_pending
    ):
        """Bullish FVGREV should invalidate when price drops below cancel_pending_price."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bullish_fvgrev_pending]
        mock_repos.trades.cancel_trade = AsyncMock()

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        # Price drops below cancel_pending_price (6000) - pivot broken
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=5999.0,
            time_context=None,
        )

        # Should cancel with 'invalidated' reason, NOT trigger
        mock_repos.trades.cancel_trade.assert_called_once_with(
            bullish_fvgrev_pending["id"], status="invalidated", closed_at=None
        )
        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_bullish_not_invalidated_when_price_above_cancel_price(
        self, mock_db_pool, mock_system_config, mock_repos, bullish_fvgrev_pending
    ):
        """Bullish FVGREV should NOT invalidate when price is above cancel_pending_price."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bullish_fvgrev_pending]
        mock_repos.trades.cancel_trade = AsyncMock()

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        # Price above cancel_pending_price (6000) AND above limit_price (6010)
        # Won't trigger (bullish triggers when price <= limit)
        # Won't invalidate (bullish invalidates when price < cancel)
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=6100.0,  # Above both cancel and limit
            time_context=None,
        )

        # Should NOT cancel (and should not trigger)
        mock_repos.trades.cancel_trade.assert_not_called()
        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_bearish_invalidated_when_price_rises_above_cancel_price(
        self, mock_db_pool, mock_system_config, mock_repos, bearish_fvgrev_pending
    ):
        """Bearish FVGREV should invalidate when price rises above cancel_pending_price."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bearish_fvgrev_pending]
        mock_repos.trades.cancel_trade = AsyncMock()

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        # Price rises above cancel_pending_price (6000) - pivot broken
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=6001.0,
            time_context=None,
        )

        # Should cancel with 'invalidated' reason, NOT trigger
        mock_repos.trades.cancel_trade.assert_called_once_with(
            bearish_fvgrev_pending["id"], status="invalidated", closed_at=None
        )
        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_bearish_not_invalidated_when_price_below_cancel_price(
        self, mock_db_pool, mock_system_config, mock_repos, bearish_fvgrev_pending
    ):
        """Bearish FVGREV should NOT invalidate when price is below cancel_pending_price."""
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bearish_fvgrev_pending]
        mock_repos.trades.cancel_trade = AsyncMock()

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        # Price below cancel_pending_price (6000) AND below limit_price (5990)
        # Won't trigger (bearish triggers when price >= limit)
        # Won't invalidate (bearish invalidates when price > cancel)
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=5900.0,  # Below both cancel and limit
            time_context=None,
        )

        # Should NOT cancel (and should not trigger)
        mock_repos.trades.cancel_trade.assert_not_called()
        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_cancel_price_never_invalidates(
        self, mock_db_pool, mock_system_config, mock_repos, bullish_pending_trade
    ):
        """Pending orders without cancel_pending_price should never be invalidated."""
        # bullish_pending_trade from fixture has no cancel_pending_price
        # and has limit_price=6945
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [bullish_pending_trade]
        mock_repos.trades.cancel_trade = AsyncMock()

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        # Price ABOVE limit (6945) - won't trigger bullish order
        # No cancel_pending_price - won't invalidate
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=7000.0,  # Above limit, won't trigger
            time_context=None,
        )

        # Should NOT call cancel_trade and should not trigger
        mock_repos.trades.cancel_trade.assert_not_called()
        service._create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_invalidation_takes_priority_over_triggering(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """If both invalidation and trigger conditions met, invalidation wins."""
        pending = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "bullish",
            "entry_price": Decimal("6010.00"),
            "limit_price": Decimal("6005.00"),  # Trigger if price <= 6005
            "cancel_pending_price": Decimal("6000.00"),  # Invalidate if price < 6000
            "quantity": 2,
            "status": "pending",
            "exit_settings": {},
        }
        mock_repos.trades.get_pending_trades_by_ticker.return_value = [pending]
        mock_repos.trades.cancel_trade = AsyncMock()

        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._create_trade = AsyncMock()

        # Price at 5998 - both below limit (6005) AND below cancel (6000)
        # Invalidation should take priority
        await service.trigger_pending_orders(
            ticker="MES1",
            current_price=5998.0,
            time_context=None,
        )

        # Should invalidate, NOT trigger
        mock_repos.trades.cancel_trade.assert_called_once()
        service._create_trade.assert_not_called()
