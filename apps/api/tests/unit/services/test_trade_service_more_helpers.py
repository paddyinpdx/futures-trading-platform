"""
Unit tests for additional TradeService helper methods.

Tests cover:
- _build_ticker_prices: Multi-ticker price aggregation
- get_open_trades_filtered: Filtered trade retrieval
- check_live_orders: Live order checking
- _get_check_time / _get_check_datetime: Time extraction helpers
"""

from datetime import date, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from constants.market import PT_TZ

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
    repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[])

    # Mock prices repository
    repos.prices = AsyncMock()
    repos.prices.get_previous_close = AsyncMock(return_value=None)

    # Mock backtest_runs repository
    repos.backtest_runs = AsyncMock()
    repos.backtest_runs.get_latest_for_date = AsyncMock(return_value=None)

    # Mock Repositories-level get_trades_for_date (unified effective-state method)
    repos.get_trades_for_date = AsyncMock(return_value=[])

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
    from schemas.system_config import SystemConfig

    return SystemConfig()


# =============================================================================
# Test: _build_ticker_prices
# =============================================================================


class TestBuildTickerPrices:
    """Test _build_ticker_prices for multi-ticker price aggregation."""

    @pytest.mark.asyncio
    async def test_builds_prices_for_all_tickers(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """Should build prices dict for SPX, MES, MNQ."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        # Mock different prices for different tickers
        async def get_price_by_ticker(ticker):
            prices = {"SPX": 6950.0, "MES": 6987.0, "MNQ": 20550.0}
            return prices.get(ticker)

        mock_price_provider.get_price = AsyncMock(side_effect=get_price_by_ticker)

        # Mock prior RTH close from levels table (get_level_by_name returns full row)
        today = date(2026, 1, 23)

        async def get_close_row(ticker, level_name):
            closes = {"SPX": 6940.0, "MES": 6970.0, "MNQ": 20500.0}
            price = closes.get(ticker)
            if price is None:
                return None
            return {
                "id": 1,
                "created_at": datetime(2026, 1, 22, 22, 0, 0),  # Yesterday (within 4 days)
                "ticker": ticker,
                "name": "prior_rth_close",
                "price": price,
                "source": "KDL",
                "display_name": "Prior RTH Close",
                "tv_alert_message": "",
            }

        mock_repos.levels.get_level_by_name = AsyncMock(side_effect=get_close_row)

        result = await service._build_ticker_prices(today)

        assert "SPX" in result
        assert "MES" in result
        assert "MNQ" in result

        assert result["SPX"]["current"] == 6950.0
        assert result["SPX"]["reference"] == 6940.0
        assert result["SPX"]["reference_type"] == "prior_rth_close"

    @pytest.mark.asyncio
    async def test_handles_missing_prices(self, mock_db_pool, mock_system_config, mock_repos):
        """Should handle None values gracefully."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = None  # No price provider

        mock_repos.levels.get_level_by_name = AsyncMock(return_value=None)

        today = date(2026, 1, 23)
        result = await service._build_ticker_prices(today)

        # Should still have entries, just with None values
        assert "SPX" in result
        assert result["SPX"]["current"] is None
        assert result["SPX"]["reference"] is None


# =============================================================================
# Test: get_open_trades_filtered
# =============================================================================


class TestGetOpenTradesFiltered:
    """Test get_open_trades_filtered delegates to repos.trades.get_non_backtest_trades."""

    @pytest.mark.asyncio
    async def test_delegates_to_non_backtest_trades(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Should delegate to repos.trades.get_non_backtest_trades with open status."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        trades = [
            {"id": uuid4(), "ticker": "MES", "status": "open"},
            {"id": uuid4(), "ticker": "MES", "status": "open"},
        ]
        mock_repos.trades.get_trades = AsyncMock(return_value=trades)

        result = await service.get_open_trades_filtered()

        assert result == trades
        mock_repos.trades.get_trades.assert_called_once_with(["open"])


# =============================================================================
# Test: check_live_orders
# =============================================================================


class TestCheckLiveOrders:
    """Test check_live_orders stub (IBKR order management pending)."""

    @pytest.mark.asyncio
    async def test_returns_empty_list(self, mock_db_pool, mock_system_config, mock_repos):
        """Stubbed check_live_orders should always return empty list."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        result = await service.check_live_orders(ticker="MES")

        assert result == []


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
        service.tz = PT_TZ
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
        pt_tz = PT_TZ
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
        pt_tz = PT_TZ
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


# =============================================================================
# Test: get_positions_pnl_update
# =============================================================================


class TestGetPositionsPnlUpdate:
    """WebSocket P&L summary must use session boundaries, not calendar-day."""

    @pytest.mark.asyncio
    async def test_uses_session_range_not_calendar_day(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Closed trades query should use session boundaries (3PM PT → 3PM PT)."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service.price_provider = None

        mock_repos.trades.get_non_backtest_trades = AsyncMock(return_value=[])
        mock_repos.trades.get_exits_for_trades = AsyncMock(return_value={})
        mock_repos.trades.count_pending_trades = AsyncMock(return_value=0)
        service.get_open_trades_filtered = AsyncMock(return_value=[])
        service._build_ticker_prices = AsyncMock(return_value={})

        # Session for Jan 15 trading date = Jan 14 3PM → Jan 15 3PM
        fixed_now = datetime(2026, 1, 15, 10, 0, tzinfo=PT_TZ)
        with patch("services.trading.trade_service.now_pt", return_value=fixed_now):
            await service.get_positions_pnl_update()

        call_args = mock_repos.trades.get_non_backtest_trades.call_args
        start_utc, end_utc = call_args[0][1], call_args[0][2]

        # Jan 14 3PM PST (UTC-8) = Jan 14 23:00 UTC
        # Jan 15 3PM PST (UTC-8) = Jan 15 23:00 UTC
        assert start_utc.hour == 23, f"Session start should be 23:00 UTC, got {start_utc}"
        assert start_utc.day == 14, f"Session start should be Jan 14, got day {start_utc.day}"
        assert end_utc.hour == 23, f"Session end should be 23:00 UTC, got {end_utc}"
        assert end_utc.day == 15, f"Session end should be Jan 15, got day {end_utc.day}"

    @pytest.mark.asyncio
    async def test_summary_includes_closed_trade_pnl(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Summary total_points should include closed trades from the session."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service.price_provider = None

        closed_trade = {
            "id": uuid4(),
            "ticker": "MNQ",
            "direction": "long",
            "entry_price": 23000.0,
            "exit_price": 23050.0,
            "pnl_points": 50.0,
            "initial_quantity": 3,
            "remaining_quantity": 0,
            "backtest_run_id": None,
        }
        mock_repos.trades.get_non_backtest_trades = AsyncMock(return_value=[closed_trade])
        mock_repos.trades.get_exits_for_trades = AsyncMock(return_value={})
        mock_repos.trades.count_pending_trades = AsyncMock(return_value=0)
        service.get_open_trades_filtered = AsyncMock(return_value=[])
        service._build_ticker_prices = AsyncMock(return_value={})

        fixed_now = datetime(2026, 1, 15, 10, 0, tzinfo=PT_TZ)
        with patch("services.trading.trade_service.now_pt", return_value=fixed_now):
            result = await service.get_positions_pnl_update()

        assert result["summary"]["total_points"] == 50.0
        assert result["closed_count"] == 1
