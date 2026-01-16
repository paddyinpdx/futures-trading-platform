"""
Unit tests for TradeManager.

Tests the critical business logic in TradeManager including:
- open_trade(): Trade opening with backtest/live/demo handling
- close_trade(): Trade closing with P&L calculation
- process_trade_alert(): Full alert processing pipeline

These tests use mocks to isolate TradeManager logic from external dependencies.
"""

from datetime import datetime, time
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytz

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for trade_manager tests")

from core.historical_time_context import HistoricalTimeContext
from core.trade_manager import TradeManager
from options.types import OptionQuote


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def base_config():
    """Base trading configuration for tests."""
    return {
        "enabled": True,
        "timezone": "America/Los_Angeles",
        "market_open": "06:30",
        "market_close": "13:00",
        "last_entry_time": "12:30",
        "default_mode": "runner",
        "min_confidence": 70,
        "max_open_trades": 5,
        "live_trading": False,
        "accounts": [
            {
                "name": "Test",
                "type": "demo",
                "account_hash": None,
                "default_ticker": "SPX",
                "enabled": True,
            },
            {
                "name": "Brokerage",
                "type": "margin",
                "account_hash": "ABC123",
                "default_ticker": "SPX",
                "enabled": True,
            },
        ],
        "active_account": "Test",
        "trade_alert_qualification": {
            "enabled": True,
            "rules": [],
        },
        "modes": {
            "runner": {
                "profit_target_pct": None,  # No fixed target
                "stop_loss_pct": 30,
                "target_mode": "option_pct",
                "breakeven": {"enabled": True, "trigger_pct": 35, "lock_pct": 5},
            },
            "scalper": {
                "profit_target_pct": 100,
                "stop_loss_pct": 50,
                "target_mode": "option_pct",
            },
        },
    }


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    return MagicMock()


@pytest.fixture
def mock_option_quote():
    """Create a mock option quote."""
    return OptionQuote(
        option_type="call",
        strike=Decimal("6000"),
        underlying_price=Decimal("5995"),
        price=Decimal("3.50"),
        intrinsic=Decimal("0.00"),
        extrinsic=Decimal("3.50"),
        delta=Decimal("0.50"),
        minutes_to_expiry=390,
        gamma=Decimal("0.05"),
        iv=Decimal("0.25"),
        source="test",
    )


@pytest.fixture
def mock_trade_repo():
    """Mock TradeRepository."""
    repo = AsyncMock()
    repo.create_trade = AsyncMock()
    repo.upsert_backtest_trade = AsyncMock()
    repo.close_trade = AsyncMock()
    repo.get_trade_by_id = AsyncMock()
    repo.get_open_trades_by_ticker = AsyncMock(return_value=[])
    repo.update_peak_pnl = AsyncMock()
    repo.update_max_drawdown = AsyncMock()
    repo.update_breakeven_triggered = AsyncMock()
    return repo


@pytest.fixture
def mock_alert_repo():
    """Mock AlertRepository."""
    repo = AsyncMock()
    repo.get_confidence_score = AsyncMock(return_value=80)
    return repo


@pytest.fixture
def mock_pricing_service(mock_option_quote):
    """Mock OptionPricingService."""
    service = AsyncMock()
    service.get_atm_quote = AsyncMock(return_value=(mock_option_quote, "SPXW250106C06000000"))
    service.get_option_quote = AsyncMock(return_value=mock_option_quote)
    service.get_historical_quote = AsyncMock(return_value=mock_option_quote)
    service.is_using_live_data = MagicMock(return_value=False)
    service.calc_intrinsic = MagicMock(return_value=Decimal("0"))
    return service


@pytest.fixture
def mock_alert_service():
    """Mock TradeAlertProcessingService."""
    service = AsyncMock()
    return service


@pytest.fixture
def mock_monitoring_service():
    """Mock TradeMonitoringService."""
    service = AsyncMock()
    return service


def create_trade_manager_with_mocks(
    config,
    mock_db_pool,
    mock_trade_repo,
    mock_alert_repo,
    mock_pricing_service,
    mock_alert_service,
    mock_monitoring_service,
    schwab_clients=None,
):
    """Create TradeManager with mocked dependencies."""
    with (
        patch("core.trade_manager.TradeAlertProcessingService", return_value=mock_alert_service),
        patch("core.trade_manager.OptionPricingService", return_value=mock_pricing_service),
        patch("core.trade_manager.TradeMonitoringService", return_value=mock_monitoring_service),
        patch("core.trade_manager.AlertRepository", return_value=mock_alert_repo),
        patch("core.trade_manager.TradeRepository", return_value=mock_trade_repo),
        patch("core.trade_manager.log_info"),
    ):
        manager = TradeManager(
            db_pool=mock_db_pool,
            config=config,
            schwab_clients=schwab_clients or {},
        )

        # Ensure mocks are properly assigned
        manager.trade_repo = mock_trade_repo
        manager.alert_repo = mock_alert_repo
        manager.pricing_service = mock_pricing_service
        manager.alert_service = mock_alert_service
        manager.monitoring_service = mock_monitoring_service

        return manager


# =============================================================================
# open_trade() Tests
# =============================================================================


class TestOpenTradeHappyPath:
    """Happy path tests for open_trade()."""

    @pytest.mark.asyncio
    async def test_opens_bullish_trade(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
        mock_option_quote,
    ):
        """Should open a bullish (call) trade successfully."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        alert_id = uuid4()
        confidence_id = uuid4()
        created_trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_price": Decimal("5995"),
            "entry_option_price": Decimal("3.50"),
            "status": "open",
            "live": False,
        }
        mock_trade_repo.create_trade.return_value = created_trade

        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "price": 5995.0,
        }

        with patch("core.trade_manager.log_info"):
            trade = await manager.open_trade(
                alert_id=alert_id,
                alert=alert,
                confidence_id=confidence_id,
                qualification_tags=["near_support"],
            )

        assert trade["option_type"] == "call"
        mock_trade_repo.create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_opens_bearish_trade(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should open a bearish (put) trade successfully."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        created_trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "put",
            "strike": Decimal("6000"),
            "entry_price": Decimal("6005"),
            "entry_option_price": Decimal("3.50"),
            "status": "open",
            "live": False,
        }
        mock_trade_repo.create_trade.return_value = created_trade

        alert = {
            "ticker": "SPX",
            "direction": "bearish",
            "price": 6005.0,
        }

        with patch("core.trade_manager.log_info"):
            trade = await manager.open_trade(
                alert_id=uuid4(),
                alert=alert,
            )

        assert trade["option_type"] == "put"

    @pytest.mark.asyncio
    async def test_uses_default_mode_config(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should use default mode configuration for targets/stops."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False}
        mock_trade_repo.create_trade.return_value = created_trade

        with patch("core.trade_manager.log_info"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
            )

        # Check the trade data passed to create_trade
        call_args = mock_trade_repo.create_trade.call_args
        trade_data = call_args[0][0]

        # Default config has profit_target_pct=None, stop_loss_pct=30
        assert trade_data["profit_target_pct"] is None
        assert float(trade_data["stop_loss_pct"]) == 30.0
        assert trade_data["management_mode"] is None  # Deprecated - set to None


class TestOpenTradeBacktestBehavior:
    """Tests for backtest-specific behavior in open_trade()."""

    @pytest.mark.asyncio
    async def test_backtest_uses_upsert(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should use upsert_backtest_trade for Backtest account."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False}
        mock_trade_repo.upsert_backtest_trade.return_value = created_trade

        with patch("core.trade_manager.log_info"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
                account_name="Backtest",
            )

        # Should call upsert, not create
        mock_trade_repo.upsert_backtest_trade.assert_called_once()
        mock_trade_repo.create_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_backtest_never_places_live_orders(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Backtest account should NEVER place real orders even if live_trading=True."""
        config = base_config.copy()
        config["live_trading"] = True  # Enable live trading

        mock_schwab = MagicMock()
        mock_schwab.place_option_order = MagicMock()

        manager = create_trade_manager_with_mocks(
            config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
            schwab_clients={"Brokerage": mock_schwab},
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False}
        mock_trade_repo.upsert_backtest_trade.return_value = created_trade

        with patch("core.trade_manager.log_info"):
            trade = await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
                account_name="Backtest",
            )

        # Schwab client should NOT be called
        mock_schwab.place_option_order.assert_not_called()
        assert trade["live"] is False

    @pytest.mark.asyncio
    async def test_backtest_uses_historical_timestamp(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Backtest trades should use historical_context.current_time for opened_at."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False}
        mock_trade_repo.upsert_backtest_trade.return_value = created_trade

        # Historical context with specific time
        tz = pytz.timezone("America/Los_Angeles")
        historical_time = tz.localize(datetime(2026, 1, 5, 7, 30, 0))
        context = HistoricalTimeContext(current_time=historical_time)

        with patch("core.trade_manager.log_info"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
                account_name="Backtest",
                historical_context=context,
            )

        # Check that opened_at was set from context
        call_args = mock_trade_repo.upsert_backtest_trade.call_args
        trade_data = call_args[0][0]
        assert trade_data["opened_at"] == historical_time

    @pytest.mark.asyncio
    async def test_backtest_sets_price_source_to_backtest(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Backtest trades should have price_source='backtest'."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False}
        mock_trade_repo.upsert_backtest_trade.return_value = created_trade

        with patch("core.trade_manager.log_info"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
                account_name="Backtest",
            )

        call_args = mock_trade_repo.upsert_backtest_trade.call_args
        trade_data = call_args[0][0]
        assert trade_data["price_source"] == "backtest"


class TestOpenTradeTestAccountSafety:
    """Tests for demo account safety in open_trade()."""

    @pytest.mark.asyncio
    async def test_demo_account_never_places_live_orders(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Test accounts should NEVER place real orders even if live_trading=True."""
        config = base_config.copy()
        config["live_trading"] = True

        mock_schwab = MagicMock()
        mock_schwab.place_option_order = MagicMock()

        manager = create_trade_manager_with_mocks(
            config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
            schwab_clients={"Test": mock_schwab},
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False}
        mock_trade_repo.create_trade.return_value = created_trade

        with patch("core.trade_manager.log_info"), patch("core.trade_manager.log_warning"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
                account_name="Test",
            )

        mock_schwab.place_option_order.assert_not_called()
        # Trade should still be created, just not live
        mock_trade_repo.create_trade.assert_called_once()


class TestOpenTradeOppositeDirectionClose:
    """Tests for closing opposite direction trades."""

    @pytest.mark.asyncio
    async def test_closes_opposite_direction_trades(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
        mock_option_quote,
    ):
        """Should close PUT when opening CALL."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        # Existing open PUT trade
        existing_put = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "put",
            "strike": Decimal("6000"),
            "entry_price": Decimal("6005"),
            "entry_option_price": Decimal("3.50"),
            "status": "open",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [existing_put]
        mock_trade_repo.get_trade_by_id.return_value = existing_put

        # Mock close_trade return
        closed_trade = {**existing_put, "status": "closed", "exit_reason": "direction_change"}
        mock_trade_repo.close_trade.return_value = closed_trade

        # New CALL trade
        new_trade = {"id": uuid4(), "option_type": "call", "status": "open", "live": False}
        mock_trade_repo.create_trade.return_value = new_trade

        with patch("core.trade_manager.log_info"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
            )

        # Should have closed the PUT trade
        mock_trade_repo.close_trade.assert_called()
        close_call_args = mock_trade_repo.close_trade.call_args
        assert close_call_args[0][0] == existing_put["id"]  # trade_id
        exit_data = close_call_args[0][1]
        assert exit_data["exit_reason"] == "direction_change"


class TestOpenTradeEdgeCases:
    """Edge case tests for open_trade()."""

    @pytest.mark.asyncio
    async def test_handles_missing_alert_id(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should handle None alert_id (manual trade)."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False, "manual": True}
        mock_trade_repo.create_trade.return_value = created_trade

        with patch("core.trade_manager.log_info"):
            await manager.open_trade(
                alert_id=None,  # Manual trade
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
            )

        # Trade should be marked as manual
        call_args = mock_trade_repo.create_trade.call_args
        trade_data = call_args[0][0]
        assert trade_data["manual"] is True

    @pytest.mark.asyncio
    async def test_unknown_account_raises_error(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should raise ValueError for unknown account."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        with pytest.raises(ValueError, match="Unknown account"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
                account_name="NonExistentAccount",
            )

    @pytest.mark.asyncio
    async def test_disabled_account_raises_error(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should raise ValueError for disabled account."""
        config = base_config.copy()
        config["accounts"] = [
            {"name": "Disabled", "type": "margin", "enabled": False, "default_ticker": "SPX"}
        ]

        manager = create_trade_manager_with_mocks(
            config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        with pytest.raises(ValueError, match="Account disabled"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
                account_name="Disabled",
            )

    @pytest.mark.asyncio
    async def test_respects_spx_price_mode_parameters(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should respect spx_price target mode with manual parameters."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False}
        mock_trade_repo.create_trade.return_value = created_trade

        with patch("core.trade_manager.log_info"):
            await manager.open_trade(
                alert_id=uuid4(),
                alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
                target_mode="spx_price",
                spx_profit_target=6020.0,
                spx_stop_loss=5980.0,
            )

        call_args = mock_trade_repo.create_trade.call_args
        trade_data = call_args[0][0]
        assert trade_data["target_mode"] == "spx_price"
        assert float(trade_data["spx_profit_target"]) == 6020.0
        assert float(trade_data["spx_stop_loss"]) == 5980.0


# =============================================================================
# close_trade() Tests
# =============================================================================


class TestCloseTradeHappyPath:
    """Happy path tests for close_trade()."""

    @pytest.mark.asyncio
    async def test_closes_trade_with_profit(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should close trade and calculate positive P&L."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        trade_id = uuid4()
        open_trade = {
            "id": trade_id,
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_price": Decimal("5995"),
            "entry_option_price": Decimal("3.50"),
            "status": "open",
            "price_source": "simulated",
            "max_drawdown_pct": Decimal("0"),
        }
        mock_trade_repo.get_trade_by_id.return_value = open_trade

        closed_trade = {
            **open_trade,
            "status": "closed",
            "exit_price": Decimal("6020"),
            "exit_option_price": Decimal("5.25"),
            "pnl_pct": Decimal("50.0"),
            "pnl_dollars": Decimal("175.0"),
            "exit_reason": "target",
        }
        mock_trade_repo.close_trade.return_value = closed_trade

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6020"),
            price=Decimal("5.25"),
            intrinsic=Decimal("20.0"),
            extrinsic=Decimal("0.25"),
            delta=Decimal("0.70"),
            minutes_to_expiry=210,
            source="test",
        )

        with patch("core.trade_manager.log_info"):
            result = await manager.close_trade(
                trade_id=trade_id,
                exit_underlying=Decimal("6020"),
                exit_quote=exit_quote,
                reason="target",
            )

        assert result["status"] == "closed"
        assert result["exit_reason"] == "target"
        mock_trade_repo.close_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_closes_trade_with_loss(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should close trade and calculate negative P&L."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        trade_id = uuid4()
        open_trade = {
            "id": trade_id,
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_price": Decimal("5995"),
            "entry_option_price": Decimal("3.50"),
            "status": "open",
            "price_source": "simulated",
            "max_drawdown_pct": Decimal("-10"),
        }
        mock_trade_repo.get_trade_by_id.return_value = open_trade

        closed_trade = {
            **open_trade,
            "status": "closed",
            "exit_price": Decimal("5970"),
            "exit_option_price": Decimal("1.75"),
            "pnl_pct": Decimal("-50.0"),
            "pnl_dollars": Decimal("-175.0"),
            "exit_reason": "stop_loss",
        }
        mock_trade_repo.close_trade.return_value = closed_trade

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("5970"),
            price=Decimal("1.75"),
            intrinsic=Decimal("0.0"),
            extrinsic=Decimal("1.75"),
            delta=Decimal("0.30"),
            minutes_to_expiry=210,
            source="test",
        )

        with patch("core.trade_manager.log_info"):
            result = await manager.close_trade(
                trade_id=trade_id,
                exit_underlying=Decimal("5970"),
                exit_quote=exit_quote,
                reason="stop_loss",
            )

        assert result["exit_reason"] == "stop_loss"


class TestCloseTradeHistoricalContext:
    """Tests for historical context in close_trade()."""

    @pytest.mark.asyncio
    async def test_uses_historical_timestamp_for_closed_at(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should use historical_context.current_time for closed_at."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        trade_id = uuid4()
        open_trade = {
            "id": trade_id,
            "entry_price": Decimal("5995"),
            "entry_option_price": Decimal("3.50"),
            "strike": Decimal("6000"),
            "option_type": "call",
            "price_source": "backtest",
            "max_drawdown_pct": Decimal("0"),
        }
        mock_trade_repo.get_trade_by_id.return_value = open_trade
        mock_trade_repo.close_trade.return_value = {**open_trade, "status": "closed"}

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6015"),
            price=Decimal("5.00"),
            intrinsic=Decimal("15.0"),
            extrinsic=Decimal("0.0"),
            delta=Decimal("0.60"),
            minutes_to_expiry=210,
            source="test",
        )

        tz = pytz.timezone("America/Los_Angeles")
        historical_time = tz.localize(datetime(2026, 1, 5, 9, 30, 0))
        context = HistoricalTimeContext(current_time=historical_time)

        with patch("core.trade_manager.log_info"):
            await manager.close_trade(
                trade_id=trade_id,
                exit_underlying=Decimal("6015"),
                exit_quote=exit_quote,
                reason="target",
                historical_context=context,
            )

        call_args = mock_trade_repo.close_trade.call_args
        exit_data = call_args[0][1]
        assert exit_data["closed_at"] == historical_time


class TestCloseTradeMaxDrawdown:
    """Tests for max drawdown tracking in close_trade()."""

    @pytest.mark.asyncio
    async def test_updates_max_drawdown_if_final_pnl_worse(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should update max_drawdown_pct if final P&L is worse than recorded."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        trade_id = uuid4()
        open_trade = {
            "id": trade_id,
            "entry_price": Decimal("5995"),
            "entry_option_price": Decimal("3.50"),
            "strike": Decimal("6000"),
            "option_type": "call",
            "price_source": "simulated",
            "max_drawdown_pct": Decimal("-20"),  # Previous worst was -20%
        }
        mock_trade_repo.get_trade_by_id.return_value = open_trade
        mock_trade_repo.close_trade.return_value = {**open_trade, "status": "closed"}

        # Exit at -60% loss (worse than -20% drawdown)
        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("5960"),
            price=Decimal("1.40"),  # 60% loss from 3.50
            intrinsic=Decimal("0.0"),
            extrinsic=Decimal("1.40"),
            delta=Decimal("0.20"),
            minutes_to_expiry=210,
            source="test",
        )

        with patch("core.trade_manager.log_info"):
            await manager.close_trade(
                trade_id=trade_id,
                exit_underlying=Decimal("5960"),
                exit_quote=exit_quote,
                reason="stop_loss",
            )

        call_args = mock_trade_repo.close_trade.call_args
        exit_data = call_args[0][1]
        # Final P&L is -60%, worse than -20%, so max_drawdown should be -60%
        assert float(exit_data["max_drawdown_pct"]) == pytest.approx(-60.0, rel=0.1)

    @pytest.mark.asyncio
    async def test_keeps_existing_drawdown_if_final_pnl_better(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should keep existing max_drawdown if final P&L is better."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        trade_id = uuid4()
        open_trade = {
            "id": trade_id,
            "entry_price": Decimal("5995"),
            "entry_option_price": Decimal("3.50"),
            "strike": Decimal("6000"),
            "option_type": "call",
            "price_source": "simulated",
            "max_drawdown_pct": Decimal("-40"),  # Had -40% drawdown
        }
        mock_trade_repo.get_trade_by_id.return_value = open_trade
        mock_trade_repo.close_trade.return_value = {**open_trade, "status": "closed"}

        # Exit at +50% profit
        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6020"),
            price=Decimal("5.25"),
            intrinsic=Decimal("20.0"),
            extrinsic=Decimal("0.25"),
            delta=Decimal("0.70"),
            minutes_to_expiry=210,
            source="test",
        )

        with patch("core.trade_manager.log_info"):
            await manager.close_trade(
                trade_id=trade_id,
                exit_underlying=Decimal("6020"),
                exit_quote=exit_quote,
                reason="target",
            )

        call_args = mock_trade_repo.close_trade.call_args
        exit_data = call_args[0][1]
        # Final P&L is +50%, better than -40%, so max_drawdown should remain -40%
        assert float(exit_data["max_drawdown_pct"]) == -40.0


# =============================================================================
# process_trade_alert() Tests
# =============================================================================


class TestProcessTradeAlertHappyPath:
    """Happy path tests for process_trade_alert()."""

    @pytest.mark.asyncio
    async def test_opens_trade_when_ready(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should open trade when alert processing returns ready_to_trade."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        alert_id = uuid4()
        confidence_id = uuid4()

        # Mock alert service to return ready_to_trade
        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="ready_to_trade",
            alert_id=alert_id,
            confidence_id=confidence_id,
            qualified_confidence=80,
            qualification_tags=["near_support"],
            alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
        )

        created_trade = {"id": uuid4(), "status": "open", "live": False}
        mock_trade_repo.create_trade.return_value = created_trade

        alert = {"ticker": "SPX", "direction": "bullish", "price": 6000.0}

        with patch("core.trade_manager.log_info"):
            result = await manager.process_trade_alert(alert)

        assert result["action"] == "opened"
        assert "trade_id" in result

    @pytest.mark.asyncio
    async def test_skips_when_trading_disabled(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return disabled when trading is off."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="skip",
            reason="trading_disabled",
        )

        result = await manager.process_trade_alert({"ticker": "SPX"})

        assert result["action"] == "disabled"

    @pytest.mark.asyncio
    async def test_skips_with_reason(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return skip with user-friendly reason."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="skip",
            alert_id=uuid4(),
            reason="confidence_too_low",
        )

        result = await manager.process_trade_alert({"ticker": "SPX"})

        assert result["action"] == "skip"
        assert result["reason"] == "confidence too low"  # Converted from snake_case


class TestProcessTradeAlertRequireApproval:
    """Tests for require_approval mode in process_trade_alert()."""

    @pytest.mark.asyncio
    async def test_creates_pending_trade_when_approval_required(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should create pending trade when require_approval=True."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        alert_id = uuid4()
        confidence_id = uuid4()

        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="ready_to_trade",
            alert_id=alert_id,
            confidence_id=confidence_id,
            qualified_confidence=80,
            qualification_tags=[],
            alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
        )

        pending_trade = {"id": uuid4(), "status": "pending"}
        mock_trade_repo.create_pending_trade = AsyncMock(return_value=pending_trade)

        # Also need to mock create_pending_trade method on manager
        manager.create_pending_trade = AsyncMock(return_value=pending_trade)

        alert = {"ticker": "SPX", "direction": "bullish", "price": 6000.0}

        with patch("core.trade_manager.log_info"):
            result = await manager.process_trade_alert(alert, require_approval=True)

        assert result["action"] == "pending"
        manager.create_pending_trade.assert_called_once()


class TestProcessTradeAlertRequiresConfirmation:
    """Tests for requires_confirmation response."""

    @pytest.mark.asyncio
    async def test_returns_confirmation_request(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return requires_confirmation when alert needs user input."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        alert_id = uuid4()

        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="requires_confirmation",
            alert_id=alert_id,
            alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
            qualified_confidence=65,
            qualification_tags=["borderline"],
            reason="borderline_confidence",
        )

        result = await manager.process_trade_alert({"ticker": "SPX"})

        assert result["action"] == "requires_confirmation"
        assert result["alert_id"] == str(alert_id)
        assert result["qualified_confidence"] == 65


# =============================================================================
# Additional Edge Cases and Error Handling
# =============================================================================


class TestTradeManagerErrorHandling:
    """Tests for error handling in TradeManager."""

    @pytest.mark.asyncio
    async def test_process_alert_handles_unexpected_action(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return error for unexpected action from alert service."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="unknown_action",  # Invalid action
        )

        with patch("core.trade_manager.log_error"):
            result = await manager.process_trade_alert({"ticker": "SPX"})

        assert result["action"] == "error"
        assert "unexpected action" in result["reason"]


class TestTradeManagerConfigValidation:
    """Tests for configuration handling."""

    @pytest.mark.asyncio
    async def test_uses_fallback_values_for_missing_config(
        self,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should use defaults when config values are missing."""
        minimal_config = {
            "accounts": [
                {"name": "Test", "type": "demo", "enabled": True, "default_ticker": "SPX"}
            ],
            "active_account": "Test",
            "modes": {},
        }

        manager = create_trade_manager_with_mocks(
            minimal_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        assert manager.market_open == time(6, 30)  # Default
        assert manager.market_close == time(13, 0)  # Default


class TestMarketHoursChecks:
    """Tests for market hours checking."""

    @pytest.mark.asyncio
    async def test_is_market_hours_at_open(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return True exactly at market open."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        assert manager.is_market_hours(time(6, 30)) is True

    @pytest.mark.asyncio
    async def test_is_market_hours_one_minute_before_close(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return True one minute before close."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        assert manager.is_market_hours(time(12, 59)) is True

    @pytest.mark.asyncio
    async def test_is_market_hours_at_close(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return False at market close."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        assert manager.is_market_hours(time(13, 0)) is False

    @pytest.mark.asyncio
    async def test_is_past_last_entry_boundary(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should correctly identify past last entry time."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        # Mock _current_time to return specific times
        manager._current_time = MagicMock(return_value=time(12, 29))
        assert manager.is_past_last_entry() is False

        manager._current_time = MagicMock(return_value=time(12, 30))
        assert manager.is_past_last_entry() is True

        manager._current_time = MagicMock(return_value=time(12, 31))
        assert manager.is_past_last_entry() is True


# =============================================================================
# check_restrictions() Tests
# =============================================================================


class TestCheckRestrictions:
    """Tests for profile-based auto-trade restrictions."""

    @pytest.mark.asyncio
    async def test_no_restrictions_returns_false(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return False when no restrictions are configured."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        # Mock profile config service with no restrictions
        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = []

        with patch(
            "core.trade_manager.get_profile_config_service",
            return_value=mock_profile_service,
        ):
            result = await manager.check_restrictions()

        assert result is False

    @pytest.mark.asyncio
    async def test_price_above_restriction_passes_when_price_is_above(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return False (allow trade) when price is above threshold."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        # Mock profile config service with price restriction
        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "price", "operator": "above", "ticker": "SPX", "value": 6000}
        ]

        # Set price_provider on the manager instance
        mock_price_provider = MagicMock()
        mock_price_provider.get_price.return_value = 6050.0
        manager.price_provider = mock_price_provider

        with patch(
            "core.trade_manager.get_profile_config_service",
            return_value=mock_profile_service,
        ):
            result = await manager.check_restrictions()

        assert result is False  # No restriction triggered

    @pytest.mark.asyncio
    async def test_price_above_restriction_fails_when_price_is_below(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return True (require approval) when price is below threshold."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        # Mock profile config service with price restriction
        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "price", "operator": "above", "ticker": "SPX", "value": 6000}
        ]

        # Set price_provider on the manager instance
        mock_price_provider = MagicMock()
        mock_price_provider.get_price.return_value = 5950.0
        manager.price_provider = mock_price_provider

        with (
            patch(
                "core.trade_manager.get_profile_config_service",
                return_value=mock_profile_service,
            ),
            patch("core.trade_manager.log_info"),
        ):
            result = await manager.check_restrictions()

        assert result is True  # Restriction triggered

    @pytest.mark.asyncio
    async def test_price_below_restriction_passes_when_price_is_below(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return False (allow trade) when price is below threshold."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "price", "operator": "below", "ticker": "SPX", "value": 6000}
        ]

        # Set price_provider on the manager instance
        mock_price_provider = MagicMock()
        mock_price_provider.get_price.return_value = 5950.0
        manager.price_provider = mock_price_provider

        with patch(
            "core.trade_manager.get_profile_config_service",
            return_value=mock_profile_service,
        ):
            result = await manager.check_restrictions()

        assert result is False  # No restriction triggered

    @pytest.mark.asyncio
    async def test_price_below_restriction_fails_when_price_is_above(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return True (require approval) when price is above 'below' threshold."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "price", "operator": "below", "ticker": "SPX", "value": 6000}
        ]

        # Price is at or above threshold - restriction fails
        mock_price_provider = MagicMock()
        mock_price_provider.get_price.return_value = 6050.0
        manager.price_provider = mock_price_provider

        with (
            patch(
                "core.trade_manager.get_profile_config_service",
                return_value=mock_profile_service,
            ),
            patch("core.trade_manager.log_info"),
        ):
            result = await manager.check_restrictions()

        assert result is True  # Restriction triggered

    @pytest.mark.asyncio
    async def test_time_before_restriction_passes_when_time_is_before(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return False (allow trade) when time is before threshold."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "time", "operator": "before", "value": "12:00"}
        ]

        # Mock current time to 10:00 AM PT - before 12:00
        mock_time = datetime(2026, 1, 8, 10, 0, 0, tzinfo=pytz.timezone("America/Los_Angeles"))
        manager._now = MagicMock(return_value=mock_time)

        with patch(
            "core.trade_manager.get_profile_config_service",
            return_value=mock_profile_service,
        ):
            result = await manager.check_restrictions()

        assert result is False  # No restriction triggered

    @pytest.mark.asyncio
    async def test_time_before_restriction_fails_when_time_is_after(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return True (require approval) when time is at or after 'before' threshold."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "time", "operator": "before", "value": "12:00"}
        ]

        # Mock current time to 1:00 PM PT - after 12:00
        mock_time = datetime(2026, 1, 8, 13, 0, 0, tzinfo=pytz.timezone("America/Los_Angeles"))
        manager._now = MagicMock(return_value=mock_time)

        with (
            patch(
                "core.trade_manager.get_profile_config_service",
                return_value=mock_profile_service,
            ),
            patch("core.trade_manager.log_info"),
        ):
            result = await manager.check_restrictions()

        assert result is True  # Restriction triggered

    @pytest.mark.asyncio
    async def test_returns_true_when_price_unavailable(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return True (require approval) when price cannot be fetched."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "price", "operator": "above", "ticker": "SPX", "value": 6000}
        ]

        # Price provider returns None
        mock_price_provider = MagicMock()
        mock_price_provider.get_price.return_value = None
        manager.price_provider = mock_price_provider

        with (
            patch(
                "core.trade_manager.get_profile_config_service",
                return_value=mock_profile_service,
            ),
            patch("core.trade_manager.log_warning"),
        ):
            result = await manager.check_restrictions()

        assert result is True  # Can't verify restriction, so require approval

    @pytest.mark.asyncio
    async def test_time_after_restriction_passes_when_time_is_after(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return False (allow trade) when time is after threshold."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "time", "operator": "after", "value": "09:00"}
        ]

        # Mock current time to 10:00 AM PT using _now method
        mock_time = datetime(2026, 1, 8, 10, 0, 0, tzinfo=pytz.timezone("America/Los_Angeles"))
        manager._now = MagicMock(return_value=mock_time)

        with patch(
            "core.trade_manager.get_profile_config_service",
            return_value=mock_profile_service,
        ):
            result = await manager.check_restrictions()

        assert result is False  # No restriction triggered

    @pytest.mark.asyncio
    async def test_time_after_restriction_fails_when_time_is_before(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return True (require approval) when time is before threshold."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "time", "operator": "after", "value": "09:00"}
        ]

        # Mock current time to 8:30 AM PT using _now method
        mock_time = datetime(2026, 1, 8, 8, 30, 0, tzinfo=pytz.timezone("America/Los_Angeles"))
        manager._now = MagicMock(return_value=mock_time)

        with (
            patch(
                "core.trade_manager.get_profile_config_service",
                return_value=mock_profile_service,
            ),
            patch("core.trade_manager.log_info"),
        ):
            result = await manager.check_restrictions()

        assert result is True  # Restriction triggered

    @pytest.mark.asyncio
    async def test_multiple_restrictions_or_logic(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should return True if ANY restriction fails (OR logic)."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        # Two restrictions: price above 6000, time after 09:00
        mock_profile_service = MagicMock()
        mock_profile_service.get_restrictions.return_value = [
            {"type": "price", "operator": "above", "ticker": "SPX", "value": 6000},
            {"type": "time", "operator": "after", "value": "09:00"},
        ]

        # Price passes (6050 > 6000) but time fails (8:30 < 9:00)
        mock_price_provider = MagicMock()
        mock_price_provider.get_price.return_value = 6050.0
        manager.price_provider = mock_price_provider

        # Mock current time to 8:30 AM PT using _now method
        mock_time = datetime(2026, 1, 8, 8, 30, 0, tzinfo=pytz.timezone("America/Los_Angeles"))
        manager._now = MagicMock(return_value=mock_time)

        with (
            patch(
                "core.trade_manager.get_profile_config_service",
                return_value=mock_profile_service,
            ),
            patch("core.trade_manager.log_info"),
        ):
            result = await manager.check_restrictions()

        assert result is True  # One restriction failed, so require approval


class TestProcessTradeAlertWithRestrictions:
    """Tests for process_trade_alert with profile restrictions."""

    @pytest.mark.asyncio
    async def test_creates_pending_order_when_restricted(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should create pending order with approval_required when restrictions apply."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        alert_id = uuid4()
        confidence_id = uuid4()

        # Mock alert service to return ready_to_trade
        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="ready_to_trade",
            alert_id=alert_id,
            confidence_id=confidence_id,
            qualified_confidence=80,
            qualification_tags=["near_support"],
            alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
        )

        # Mock restriction check to return True (restrictions apply)
        manager.check_restrictions = AsyncMock(return_value=True)

        # Mock create_pending_trade
        pending_trade = {
            "id": uuid4(),
            "status": "pending",
            "approval_required": True,
        }
        manager.create_pending_trade = AsyncMock(return_value=pending_trade)

        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "price": 6000.0,
        }

        with patch("core.trade_manager.log_info"):
            result = await manager.process_trade_alert(alert)

        assert result["action"] == "approval_required"
        assert result["reason"] == "profile restrictions"

        # Verify create_pending_trade was called with approval_required=True
        manager.create_pending_trade.assert_called_once()
        call_kwargs = manager.create_pending_trade.call_args
        assert call_kwargs.kwargs.get("approval_required") is True

    @pytest.mark.asyncio
    async def test_opens_trade_normally_when_no_restrictions(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should open trade normally when no restrictions apply."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        alert_id = uuid4()
        confidence_id = uuid4()
        trade_id = uuid4()

        # Mock alert service to return ready_to_trade
        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="ready_to_trade",
            alert_id=alert_id,
            confidence_id=confidence_id,
            qualified_confidence=80,
            qualification_tags=["near_support"],
            alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
        )

        # Mock restriction check to return False (no restrictions)
        manager.check_restrictions = AsyncMock(return_value=False)

        # Mock open_trade
        opened_trade = {
            "id": trade_id,
            "status": "open",
            "option_type": "call",
        }
        manager.open_trade = AsyncMock(return_value=opened_trade)

        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "price": 6000.0,
        }

        with patch("core.trade_manager.log_info"):
            result = await manager.process_trade_alert(alert)

        assert result["action"] == "opened"

        # Verify open_trade was called (not create_pending_trade)
        manager.open_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_applies_restrictions_during_backtest(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
    ):
        """Should apply restrictions uniformly during backtesting (same as live)."""
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        from services.alert_processing import TradeAlertProcessingResult

        alert_id = uuid4()
        confidence_id = uuid4()

        # Mock alert service to return ready_to_trade
        mock_alert_service.process_trade_alert.return_value = TradeAlertProcessingResult(
            action="ready_to_trade",
            alert_id=alert_id,
            confidence_id=confidence_id,
            qualified_confidence=80,
            qualification_tags=["near_support"],
            alert={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
        )

        # Mock check_restrictions to return True (restrictions apply)
        manager.check_restrictions = AsyncMock(return_value=True)

        # Mock create_pending_trade
        pending_trade = {"id": uuid4(), "status": "pending", "approval_required": True}
        manager.create_pending_trade = AsyncMock(return_value=pending_trade)

        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "price": 6000.0,
        }

        # Create a mock historical context for backtesting
        mock_historical_context = MagicMock(spec=HistoricalTimeContext)

        with patch("core.trade_manager.log_info"):
            result = await manager.process_trade_alert(
                alert,
                account_name="Backtest",
                historical_context=mock_historical_context,
            )

        # Restrictions should apply even during backtest - creates approval_required pending order
        assert result["action"] == "approval_required"
        manager.check_restrictions.assert_called_once()


# =============================================================================
# check_open_trades() Tests - Historical Context Passthrough
# =============================================================================


class TestCheckOpenTradesHistoricalContext:
    """Tests that check_open_trades properly passes historical_context through to close_trade.

    This tests the fix for a bug where backtest trades were closed with TODAY's
    timestamp instead of the simulated historical timestamp. The issue was that
    check_open_trades received historical_context but didn't pass it to close_trade.
    """

    @pytest.mark.asyncio
    async def test_passes_historical_context_to_close_trade(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
        mock_option_quote,
    ):
        """Should pass historical_context to close_trade when processing exits.

        This ensures backtest trades are closed with the simulated timestamp
        rather than the current time (datetime.now()).
        """
        from decimal import Decimal

        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        # Create a mock historical context with a specific backtest time
        tz = pytz.timezone("America/Los_Angeles")
        backtest_time = tz.localize(datetime(2026, 1, 14, 12, 30, 0))  # Jan 14 at 12:30 PM
        mock_historical_context = MagicMock(spec=HistoricalTimeContext)
        mock_historical_context.current_time = backtest_time

        # Create mock trade data
        trade_id = uuid4()
        mock_trade = {
            "id": trade_id,
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_price": Decimal("5995"),
            "entry_option_price": Decimal("3.50"),
            "status": "open",
            "live": False,
            "direction": "bullish",
            "trading_account": "Backtest",
        }

        # Mock the trade repository to return the trade
        mock_trade_repo.get_trade_by_id.return_value = mock_trade

        # Create exit decision from monitoring service
        # Import the data class for creating exit decisions
        from services.trade_monitoring import TradeExitDecision, TradeMonitoringResult

        exit_decision = TradeExitDecision(
            trade_id=trade_id,
            trade=mock_trade,
            reason="settlement",
            exit_quote=mock_option_quote,
            exit_underlying=Decimal("6000"),
        )

        # Mock monitoring service to return an exit decision
        monitoring_result = TradeMonitoringResult(
            exits=[exit_decision],
            pending_triggers=[],
            breakeven_triggers=[],
            peak_pnl_updates=[],
            max_drawdown_updates=[],
        )
        mock_monitoring_service.check_open_trades.return_value = monitoring_result

        # Mock close_trade to capture the call and return a completed trade
        closed_trade = {**mock_trade, "status": "closed", "exit_reason": "settlement"}
        mock_trade_repo.close_trade.return_value = closed_trade

        # Call check_open_trades with historical_context
        with patch("core.trade_manager.log_info"):
            await manager.check_open_trades(
                ticker="SPX",
                current_price=6000.0,
                historical_context=mock_historical_context,
                account_name="Backtest",
            )

        # Verify close_trade in repository was called with the simulation timestamp
        mock_trade_repo.close_trade.assert_called_once()
        call_args = mock_trade_repo.close_trade.call_args
        exit_data = call_args[0][1]  # Second positional argument is exit_data dict

        # The key assertion: closed_at should be the historical context time
        assert exit_data["closed_at"] == backtest_time, (
            f"Expected closed_at to be {backtest_time}, but got {exit_data.get('closed_at')}. "
            "This indicates historical_context is not being passed through to close_trade."
        )

    @pytest.mark.asyncio
    async def test_uses_current_time_when_no_historical_context(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_alert_repo,
        mock_pricing_service,
        mock_alert_service,
        mock_monitoring_service,
        mock_option_quote,
    ):
        """Should use None for closed_at (defaulting to NOW()) when no historical_context.

        For live trading, we want the repository to use NOW() for the closed_at timestamp.
        """
        manager = create_trade_manager_with_mocks(
            base_config,
            mock_db_pool,
            mock_trade_repo,
            mock_alert_repo,
            mock_pricing_service,
            mock_alert_service,
            mock_monitoring_service,
        )

        # Create mock trade data
        trade_id = uuid4()
        mock_trade = {
            "id": trade_id,
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_price": Decimal("5995"),
            "entry_option_price": Decimal("3.50"),
            "status": "open",
            "live": False,
            "direction": "bullish",
            "trading_account": "Test",
        }

        mock_trade_repo.get_trade_by_id.return_value = mock_trade

        from services.trade_monitoring import TradeExitDecision, TradeMonitoringResult

        exit_decision = TradeExitDecision(
            trade_id=trade_id,
            trade=mock_trade,
            reason="stop_loss",
            exit_quote=mock_option_quote,
            exit_underlying=Decimal("5990"),
        )

        monitoring_result = TradeMonitoringResult(
            exits=[exit_decision],
            pending_triggers=[],
            breakeven_triggers=[],
            peak_pnl_updates=[],
            max_drawdown_updates=[],
        )
        mock_monitoring_service.check_open_trades.return_value = monitoring_result

        closed_trade = {**mock_trade, "status": "closed", "exit_reason": "stop_loss"}
        mock_trade_repo.close_trade.return_value = closed_trade

        # Call check_open_trades WITHOUT historical_context (live trading)
        with (
            patch("core.trade_manager.log_info"),
            patch("utils.broadcaster.broadcast_trade_update"),
            patch("utils.broadcaster.broadcast_positions_snapshot"),
        ):
            await manager.check_open_trades(
                ticker="SPX",
                current_price=5990.0,
                historical_context=None,  # No historical context = live trading
                account_name=None,
            )

        # Verify close_trade was called with closed_at=None (repo will use NOW())
        mock_trade_repo.close_trade.assert_called_once()
        call_args = mock_trade_repo.close_trade.call_args
        exit_data = call_args[0][1]

        assert exit_data["closed_at"] is None, (
            f"Expected closed_at to be None for live trading, but got {exit_data.get('closed_at')}. "
            "The repository should default to NOW() when closed_at is None."
        )
