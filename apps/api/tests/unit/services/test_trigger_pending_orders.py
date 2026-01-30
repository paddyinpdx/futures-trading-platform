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
