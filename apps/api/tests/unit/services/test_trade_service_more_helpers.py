"""
Unit tests for additional TradeService helper methods.

Tests cover:
- _build_ticker_prices: Multi-ticker price aggregation
- _build_lvlrev_scale_out_settings: Level reversal scale-out builder
- get_open_trades_filtered: Filtered trade retrieval
- check_live_orders: Live order checking
- _get_check_time / _get_check_datetime: Time extraction helpers
"""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytz

pydantic = pytest.importorskip("pydantic", reason="pydantic required")


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    return MagicMock()


@pytest.fixture
def mock_repos():
    """Create mock repositories."""
    repos = MagicMock()

    # Mock trades repository
    repos.trades = AsyncMock()
    repos.trades.get_open_trades_by_run_id = AsyncMock(return_value=[])
    repos.trades.get_open_trades_non_backtest = AsyncMock(return_value=[])
    repos.trades.get_open_trades_non_backtest_after = AsyncMock(return_value=[])
    repos.trades.get_live_trades_by_ticker = AsyncMock(return_value=[])

    # Mock prices repository
    repos.prices = AsyncMock()
    repos.prices.get_previous_close = AsyncMock(return_value=None)

    # Mock backtest_runs repository
    repos.backtest_runs = AsyncMock()
    repos.backtest_runs.get_latest_for_date = AsyncMock(return_value=None)

    return repos


@pytest.fixture
def mock_price_provider():
    """Create mock price provider."""
    provider = AsyncMock()
    provider.get_price = AsyncMock(return_value=6950.0)
    return provider


@pytest.fixture
def mock_system_config():
    """Create mock system config."""
    from schemas.system_config import AccountConfig, SystemConfig

    return SystemConfig(
        accounts=[AccountConfig(name="Test", type="demo", default_ticker="MES1")],
        active_account="Test",
    )


# =============================================================================
# Test: _build_ticker_prices
# =============================================================================


class TestBuildTickerPrices:
    """Test _build_ticker_prices for multi-ticker price aggregation."""

    @pytest.mark.asyncio
    async def test_builds_prices_for_all_tickers(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """Should build prices dict for SPX, MES1, MNQ1."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        # Mock different prices for different tickers
        async def get_price_by_ticker(ticker):
            prices = {"SPX": 6950.0, "MES1": 6987.0, "MNQ1": 20550.0}
            return prices.get(ticker)

        mock_price_provider.get_price = AsyncMock(side_effect=get_price_by_ticker)

        # Mock previous close
        async def get_prev_close(ticker, today_date):
            closes = {"SPX": 6940.0, "MES1": 6970.0, "MNQ1": 20500.0}
            return closes.get(ticker)

        mock_repos.prices.get_previous_close = AsyncMock(side_effect=get_prev_close)

        today = date(2026, 1, 23)
        result = await service._build_ticker_prices(today)

        assert "SPX" in result
        assert "MES1" in result
        assert "MNQ1" in result

        assert result["SPX"]["current"] == 6950.0
        assert result["SPX"]["reference"] == 6940.0
        assert result["SPX"]["reference_type"] == "prev_close"

    @pytest.mark.asyncio
    async def test_handles_missing_prices(self, mock_db_pool, mock_system_config, mock_repos):
        """Should handle None values gracefully."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = None  # No price provider

        mock_repos.prices.get_previous_close = AsyncMock(return_value=None)

        today = date(2026, 1, 23)
        result = await service._build_ticker_prices(today)

        # Should still have entries, just with None values
        assert "SPX" in result
        assert result["SPX"]["current"] is None
        assert result["SPX"]["reference"] is None


# =============================================================================
# Test: _build_lvlrev_scale_out_settings
# =============================================================================


class TestBuildLvlrevScaleOutSettings:
    """Test _build_lvlrev_scale_out_settings for level reversal scale-out."""

    @pytest.mark.asyncio
    async def test_builds_scale_out_from_profile(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Should build scale-out settings from profile configuration."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        # Mock profile config service
        mock_profile_settings = MagicMock()
        mock_exit_strategy = MagicMock()
        mock_exit_strategy.targets = [
            MagicMock(points=10.0, quantity_pct=50),
            MagicMock(points=20.0, quantity_pct=30),
        ]
        mock_exit_strategy.runner_breakeven_trigger = 15.0
        mock_exit_strategy.stop_loss_points = 10.0
        mock_profile_settings.level_reversal_strategy.exit_strategy = mock_exit_strategy

        mock_config_service = MagicMock()
        mock_config_service.get_profile_settings = AsyncMock(return_value=mock_profile_settings)

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=mock_config_service,
        ):
            result = await service._build_lvlrev_scale_out_settings(trade_quantity=10)

        assert result is not None
        # Result now returns {"scale_out": {...}, "stop_loss_points": ...}
        assert result["scale_out"]["enabled"] is True
        assert len(result["scale_out"]["targets"]) == 2
        assert result["scale_out"]["targets"][0]["points"] == 10.0
        assert result["scale_out"]["targets"][0]["quantity"] == 5  # 50% of 10
        assert result["scale_out"]["targets"][1]["points"] == 20.0
        assert result["scale_out"]["targets"][1]["quantity"] == 3  # 30% of 10
        assert result["scale_out"]["runner_breakeven_trigger"] == 15.0
        assert result["stop_loss_points"] == 10.0

    @pytest.mark.asyncio
    async def test_single_contract_exits_at_first_target(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Single contract should exit 100% at first target."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        mock_profile_settings = MagicMock()
        mock_exit_strategy = MagicMock()
        mock_exit_strategy.targets = [
            MagicMock(points=10.0, quantity_pct=50),
            MagicMock(points=20.0, quantity_pct=50),
        ]
        mock_exit_strategy.runner_breakeven_trigger = None
        mock_exit_strategy.stop_loss_points = 10.0
        mock_profile_settings.level_reversal_strategy.exit_strategy = mock_exit_strategy

        mock_config_service = MagicMock()
        mock_config_service.get_profile_settings = AsyncMock(return_value=mock_profile_settings)

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=mock_config_service,
        ):
            result = await service._build_lvlrev_scale_out_settings(trade_quantity=1)

        assert result is not None
        # Single contract = only 1 target, quantity = 1
        assert len(result["scale_out"]["targets"]) == 1
        assert result["scale_out"]["targets"][0]["quantity"] == 1

    @pytest.mark.asyncio
    async def test_no_config_service_returns_none(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Missing config service should return None."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=None,
        ):
            result = await service._build_lvlrev_scale_out_settings(trade_quantity=10)

        assert result is None

    @pytest.mark.asyncio
    async def test_ensures_minimum_quantity_of_one(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Small percentages should still yield at least 1 contract."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        mock_profile_settings = MagicMock()
        mock_exit_strategy = MagicMock()
        # Very small percentage that would round to 0
        mock_exit_strategy.targets = [
            MagicMock(points=10.0, quantity_pct=5),  # 5% of 2 = 0.1 -> rounds to 1
        ]
        mock_exit_strategy.runner_breakeven_trigger = None
        mock_exit_strategy.stop_loss_points = 10.0
        mock_profile_settings.level_reversal_strategy.exit_strategy = mock_exit_strategy

        mock_config_service = MagicMock()
        mock_config_service.get_profile_settings = AsyncMock(return_value=mock_profile_settings)

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=mock_config_service,
        ):
            result = await service._build_lvlrev_scale_out_settings(trade_quantity=2)

        assert result["scale_out"]["targets"][0]["quantity"] == 1  # Minimum 1


# =============================================================================
# Test: get_open_trades_filtered
# =============================================================================


class TestGetOpenTradesFiltered:
    """Test get_open_trades_filtered for backtest-aware filtering."""

    @pytest.mark.asyncio
    async def test_no_backtest_returns_non_backtest_trades(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """When no backtest exists, return non-backtest trades."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        # No backtest run for today
        mock_repos.backtest_runs.get_latest_for_date = AsyncMock(return_value=None)

        live_trades = [
            {"id": uuid4(), "ticker": "MES1", "status": "open"},
            {"id": uuid4(), "ticker": "MES1", "status": "open"},
        ]
        mock_repos.trades.get_open_trades_non_backtest = AsyncMock(return_value=live_trades)

        # Mock timezone
        pt_tz = pytz.timezone("America/Los_Angeles")
        service.tz = pt_tz

        result = await service.get_open_trades_filtered()

        assert len(result) == 2
        mock_repos.trades.get_open_trades_non_backtest.assert_called_once()

    @pytest.mark.asyncio
    async def test_with_backtest_returns_backtest_trades(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """When backtest exists, return backtest trades."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        run_id = uuid4()
        mock_repos.backtest_runs.get_latest_for_date = AsyncMock(
            return_value={"id": run_id, "completed_at": None}
        )

        backtest_trades = [
            {"id": uuid4(), "ticker": "MES1", "status": "open", "backtest_run_id": run_id},
        ]
        mock_repos.trades.get_open_trades_by_run_id = AsyncMock(return_value=backtest_trades)

        pt_tz = pytz.timezone("America/Los_Angeles")
        service.tz = pt_tz

        result = await service.get_open_trades_filtered()

        assert len(result) == 1
        mock_repos.trades.get_open_trades_by_run_id.assert_called_once()

    @pytest.mark.asyncio
    async def test_with_completed_backtest_includes_live_after(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """After backtest completes, include live trades opened after."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        run_id = uuid4()
        pt_tz = pytz.timezone("America/Los_Angeles")
        completed_at = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))

        mock_repos.backtest_runs.get_latest_for_date = AsyncMock(
            return_value={"id": run_id, "completed_at": completed_at}
        )

        backtest_trades = [
            {"id": uuid4(), "ticker": "MES1", "backtest_run_id": run_id},
        ]
        live_trades_after = [
            {"id": uuid4(), "ticker": "MES1", "backtest_run_id": None},
        ]

        mock_repos.trades.get_open_trades_by_run_id = AsyncMock(return_value=backtest_trades)
        mock_repos.trades.get_open_trades_non_backtest_after = AsyncMock(
            return_value=live_trades_after
        )

        service.tz = pt_tz

        result = await service.get_open_trades_filtered()

        # Should include both backtest and live trades after
        assert len(result) == 2


# =============================================================================
# Test: check_live_orders
# =============================================================================


class TestCheckLiveOrders:
    """Test check_live_orders for broker order status checking."""

    @pytest.mark.asyncio
    async def test_no_live_trades_returns_empty(self, mock_db_pool, mock_system_config, mock_repos):
        """No live trades should return empty list."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        mock_repos.trades.get_live_trades_by_ticker = AsyncMock(return_value=[])

        result = await service.check_live_orders(ticker="MES1")

        assert result == []

    @pytest.mark.asyncio
    async def test_trade_without_account_skipped(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Trade without trading_account should be skipped."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service.schwab_clients = {}

        live_trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "trading_account": None,  # No account
            "broker_order_id": "123",
        }
        mock_repos.trades.get_live_trades_by_ticker = AsyncMock(return_value=[live_trade])

        result = await service.check_live_orders(ticker="MES1")

        assert result == []

    @pytest.mark.asyncio
    async def test_trade_without_order_id_skipped(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Trade without broker_order_id should be skipped."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service.schwab_clients = {"Schwab": MagicMock()}

        live_trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "trading_account": "Schwab",
            "broker_order_id": None,  # No order ID
        }
        mock_repos.trades.get_live_trades_by_ticker = AsyncMock(return_value=[live_trade])

        result = await service.check_live_orders(ticker="MES1")

        assert result == []

    @pytest.mark.asyncio
    async def test_filled_order_closes_trade(self, mock_db_pool, mock_system_config, mock_repos):
        """Filled broker order should close the trade."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        # Setup mock Schwab client
        mock_schwab = AsyncMock()
        # SchwabClient.get_order_status is synchronous and returns OrderResult dataclass
        from brokers.schwab.client import OrderResult
        from unittest.mock import Mock

        mock_order_result = OrderResult(
            order_id="ORDER123",
            status="FILLED",
            symbol="MES1",
            filled_price=6960.0,
        )
        mock_schwab.get_order_status = Mock(return_value=mock_order_result)
        service.schwab_clients = {"Schwab": mock_schwab}

        live_trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "trading_account": "Schwab",
            "broker_order_id": "ORDER123",
            "entry_price": Decimal("6950.00"),
        }
        mock_repos.trades.get_live_trades_by_ticker = AsyncMock(return_value=[live_trade])

        closed_trade = {"id": live_trade["id"], "status": "closed"}
        service.close_trade = AsyncMock(return_value=closed_trade)

        result = await service.check_live_orders(ticker="MES1")

        assert len(result) == 1
        service.close_trade.assert_called_once_with(
            live_trade["id"],
            6960.0,  # Filled price
            "broker_filled",  # Fixed exit reason (not from order_type anymore)
        )

    @pytest.mark.asyncio
    async def test_pending_order_not_closed(self, mock_db_pool, mock_system_config, mock_repos):
        """Pending broker order should not close the trade."""
        from services.trading.trade_service import TradeService
        from brokers.schwab.client import OrderResult
        from unittest.mock import Mock

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        # SchwabClient.get_order_status is synchronous and returns OrderResult dataclass
        mock_schwab = AsyncMock()
        mock_order_result = OrderResult(
            order_id="ORDER123",
            status="PENDING",
            symbol="MES1",
        )
        mock_schwab.get_order_status = Mock(return_value=mock_order_result)
        service.schwab_clients = {"Schwab": mock_schwab}

        live_trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "trading_account": "Schwab",
            "broker_order_id": "ORDER123",
            "entry_price": Decimal("6950.00"),
        }
        mock_repos.trades.get_live_trades_by_ticker = AsyncMock(return_value=[live_trade])

        service.close_trade = AsyncMock()

        result = await service.check_live_orders(ticker="MES1")

        assert result == []
        service.close_trade.assert_not_called()


# =============================================================================
# Test: _get_check_time / _get_check_datetime
# =============================================================================


class TestTimeExtractionHelpers:
    """Test _get_check_time and _get_check_datetime helpers."""

    @pytest.fixture
    def alert_processing_service(self, mock_db_pool):
        """Create TradeAlertProcessingService for testing."""
        from services.alert_processing import TradeAlertProcessingService

        service = MagicMock(spec=TradeAlertProcessingService)
        service.tz = pytz.timezone("America/Los_Angeles")
        return service

    def test_get_check_time_from_alert_timestamp(self, alert_processing_service):
        """Should extract time from alert timestamp."""
        from services.alert_processing import TradeAlertProcessingService

        # Get real method
        real_method = TradeAlertProcessingService._get_check_time

        alert = {"timestamp": "2026-01-23T10:30:00-08:00"}

        result = real_method(alert_processing_service, alert, simulation_timestamp=None)

        assert result is not None
        assert result.hour == 10
        assert result.minute == 30

    def test_get_check_time_from_simulation_timestamp(self, alert_processing_service):
        """Should use simulation_timestamp when no alert timestamp."""
        from services.alert_processing import TradeAlertProcessingService

        real_method = TradeAlertProcessingService._get_check_time

        alert = {}  # No timestamp
        pt_tz = pytz.timezone("America/Los_Angeles")
        sim_time = pt_tz.localize(datetime(2026, 1, 23, 11, 45, 0))

        result = real_method(alert_processing_service, alert, simulation_timestamp=sim_time)

        assert result is not None
        assert result.hour == 11
        assert result.minute == 45

    def test_get_check_time_returns_none_when_no_source(self, alert_processing_service):
        """Should return None when no timestamp available."""
        from services.alert_processing import TradeAlertProcessingService

        real_method = TradeAlertProcessingService._get_check_time

        alert = {}  # No timestamp
        result = real_method(alert_processing_service, alert, simulation_timestamp=None)

        assert result is None

    def test_get_check_datetime_from_alert_timestamp(self, alert_processing_service):
        """Should extract full datetime from alert timestamp."""
        from services.alert_processing import TradeAlertProcessingService

        real_method = TradeAlertProcessingService._get_check_datetime

        alert = {"timestamp": "2026-01-23T10:30:00-08:00"}

        result = real_method(alert_processing_service, alert, simulation_timestamp=None)

        assert result is not None
        assert result.year == 2026
        assert result.month == 1
        assert result.day == 23
        assert result.hour == 10
        assert result.minute == 30

    def test_get_check_datetime_from_simulation(self, alert_processing_service):
        """Should use simulation_timestamp for datetime."""
        from services.alert_processing import TradeAlertProcessingService

        real_method = TradeAlertProcessingService._get_check_datetime

        alert = {}
        pt_tz = pytz.timezone("America/Los_Angeles")
        sim_time = pt_tz.localize(datetime(2026, 1, 23, 11, 45, 0))

        result = real_method(alert_processing_service, alert, simulation_timestamp=sim_time)

        assert result == sim_time

    def test_get_check_datetime_returns_none_when_no_source(self, alert_processing_service):
        """Should return None when no datetime available."""
        from services.alert_processing import TradeAlertProcessingService

        real_method = TradeAlertProcessingService._get_check_datetime

        alert = {}
        result = real_method(alert_processing_service, alert, simulation_timestamp=None)

        assert result is None

    def test_get_check_time_handles_naive_timestamp(self, alert_processing_service):
        """Should handle naive timestamps by localizing."""
        from services.alert_processing import TradeAlertProcessingService

        real_method = TradeAlertProcessingService._get_check_time

        # Naive timestamp (no timezone)
        alert = {"timestamp": "2026-01-23T10:30:00"}

        result = real_method(alert_processing_service, alert, simulation_timestamp=None)

        # Should still extract time (after localization)
        assert result is not None
        assert result.hour == 10
        assert result.minute == 30

    def test_get_check_time_handles_invalid_timestamp(self, alert_processing_service):
        """Should return None for invalid timestamp."""
        from services.alert_processing import TradeAlertProcessingService

        real_method = TradeAlertProcessingService._get_check_time

        alert = {"timestamp": "not-a-valid-timestamp"}

        result = real_method(alert_processing_service, alert, simulation_timestamp=None)

        assert result is None
