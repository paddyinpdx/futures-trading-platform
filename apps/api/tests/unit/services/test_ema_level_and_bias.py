"""
Unit tests for EMA level retrieval.

Tests cover:
- _get_ema_level: EMA level retrieval with fallback paths
"""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytz

pydantic = pytest.importorskip("pydantic", reason="pydantic required")


# =============================================================================
# Test: _get_ema_level
# =============================================================================


class TestGetEmaLevel:
    """Test _get_ema_level for EMA retrieval with multiple paths."""

    @pytest.fixture
    def mock_repos(self):
        """Create mock repositories."""
        repos = MagicMock()
        repos.levels = AsyncMock()
        repos.levels.get_level_by_name = AsyncMock(return_value=None)
        repos.levels.get_at_time = AsyncMock(return_value=None)
        return repos

    @pytest.fixture
    def mock_monitoring_service(self, mock_repos):
        """Create mock monitoring service."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        service = MagicMock(spec=TradeMonitoringService)
        service.repos = mock_repos
        return service

    @pytest.mark.asyncio
    async def test_live_mode_returns_ticker_ema(self, mock_repos, mock_monitoring_service):
        """Live mode should return EMA from database for the ticker."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        # Setup mock
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        # Get real method
        real_method = TradeMonitoringService._get_ema_level

        result = await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="5m",
            period=8,
            time_context=None,  # Live mode
        )

        assert result == 6950.0
        mock_repos.levels.get_level_by_name.assert_called_with("MES1", "5m8EMA")

    @pytest.mark.asyncio
    async def test_live_mode_returns_none_when_no_ema(self, mock_repos, mock_monitoring_service):
        """Live mode should return None if no EMA found anywhere (including computed)."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        mock_repos.levels.get_level_by_name.return_value = None
        # Compute fallback also returns None (no price data)
        mock_monitoring_service._compute_ema_from_db_prices = AsyncMock(return_value=None)

        real_method = TradeMonitoringService._get_ema_level

        result = await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="5m",
            period=8,
            time_context=None,
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_backtest_uses_time_context_levels(self, mock_repos, mock_monitoring_service):
        """Backtest mode should use pre-loaded levels from time_context."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        # Create time_context with levels
        pt_tz = pytz.timezone("America/Los_Angeles")
        time_context = MagicMock()
        time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        time_context.levels = {"MES1": {"5m8EMA": 6955.0}}  # Has levels = backtest mode
        time_context.get_level = MagicMock(return_value=6955.0)

        real_method = TradeMonitoringService._get_ema_level

        result = await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="5m",
            period=8,
            time_context=time_context,
        )

        assert result == 6955.0
        time_context.get_level.assert_called_with("MES1", "5m8EMA")

    @pytest.mark.asyncio
    async def test_different_timeframe_and_period(self, mock_repos, mock_monitoring_service):
        """Should correctly construct level name for different timeframes."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        real_method = TradeMonitoringService._get_ema_level

        await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="1h",
            period=21,
            time_context=None,
        )

        mock_repos.levels.get_level_by_name.assert_called_with("MES1", "1h21EMA")

    @pytest.mark.asyncio
    async def test_backtest_compute_from_prices_fallback(self, mock_repos, mock_monitoring_service):
        """Backtest should compute EMA from prices when not in levels."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        pt_tz = pytz.timezone("America/Los_Angeles")
        time_context = MagicMock()
        time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        time_context.levels = [{"name": "other_level"}]  # Has levels but not the EMA we want
        time_context.get_level = MagicMock(return_value=None)
        time_context.get_computed_ema = MagicMock(return_value=6042.5)

        real_method = TradeMonitoringService._get_ema_level

        result = await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="5m",
            period=5,
            time_context=time_context,
        )

        assert result == 6042.5
        time_context.get_computed_ema.assert_called_with("MES1", "5m", 5)

    @pytest.mark.asyncio
    async def test_live_mode_compute_from_prices_fallback(
        self, mock_repos, mock_monitoring_service
    ):
        """Live mode should compute EMA from DB prices when not in levels table."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        mock_repos.levels.get_level_by_name.return_value = None
        mock_monitoring_service._compute_ema_from_db_prices = AsyncMock(return_value=6038.75)

        real_method = TradeMonitoringService._get_ema_level

        result = await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="5m",
            period=5,
            time_context=None,
        )

        assert result == 6038.75
        mock_monitoring_service._compute_ema_from_db_prices.assert_called_with("MES1", "5m", 5)

    @pytest.mark.asyncio
    async def test_backtest_compute_returns_none_when_insufficient_data(
        self, mock_repos, mock_monitoring_service
    ):
        """Backtest compute fallback returns None when not enough price data."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        pt_tz = pytz.timezone("America/Los_Angeles")
        time_context = MagicMock()
        time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        time_context.levels = [{"name": "other_level"}]
        time_context.get_level = MagicMock(return_value=None)
        time_context.get_computed_ema = MagicMock(return_value=None)

        real_method = TradeMonitoringService._get_ema_level

        result = await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="5m",
            period=5,
            time_context=time_context,
        )

        assert result is None
