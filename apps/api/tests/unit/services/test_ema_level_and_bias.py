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
    async def test_live_mode_fallback_to_spx(self, mock_repos, mock_monitoring_service):
        """Live mode should fallback to SPX if ticker has no EMA."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        # First call for MES1 returns None, second for SPX returns value
        async def mock_get_level(ticker, level_name):
            if ticker == "SPX":
                return {"price": 6945.0}
            return None

        mock_repos.levels.get_level_by_name = AsyncMock(side_effect=mock_get_level)

        real_method = TradeMonitoringService._get_ema_level

        result = await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="5m",
            period=8,
            time_context=None,
        )

        assert result == 6945.0
        # Should have called for both MES1 and SPX
        assert mock_repos.levels.get_level_by_name.call_count == 2

    @pytest.mark.asyncio
    async def test_live_mode_returns_none_when_no_ema(self, mock_repos, mock_monitoring_service):
        """Live mode should return None if no EMA found anywhere."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        mock_repos.levels.get_level_by_name.return_value = None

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
    async def test_backtest_fallback_to_db_for_spx(self, mock_repos, mock_monitoring_service):
        """Backtest should fallback to DB for SPX if not in time_context."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        pt_tz = pytz.timezone("America/Los_Angeles")
        time_context = MagicMock()
        time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        time_context.levels = {"MES1": {}}  # Has levels but no EMA
        time_context.get_level = MagicMock(return_value=None)  # No level found

        # Mock the fallback DB query
        mock_repos.levels.get_at_time = AsyncMock(return_value={"price": 6948.0})

        real_method = TradeMonitoringService._get_ema_level
        mock_monitoring_service._get_fallback_ema_from_db = AsyncMock(return_value=6948.0)

        result = await real_method(
            mock_monitoring_service,
            ticker="MES1",
            timeframe="5m",
            period=8,
            time_context=time_context,
        )

        assert result == 6948.0

    @pytest.mark.asyncio
    async def test_spx_ticker_no_fallback_needed(self, mock_repos, mock_monitoring_service):
        """SPX ticker should not try fallback to SPX (it IS SPX)."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        real_method = TradeMonitoringService._get_ema_level

        result = await real_method(
            mock_monitoring_service,
            ticker="SPX",
            timeframe="5m",
            period=8,
            time_context=None,
        )

        assert result == 6950.0
        # Should only call once (no fallback since ticker IS SPX)
        mock_repos.levels.get_level_by_name.assert_called_once_with("SPX", "5m8EMA")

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


# =============================================================================
# Test: _count_nearby_levels
# =============================================================================


class TestCountNearbyLevels:
    """Test _count_nearby_levels helper function."""

    @pytest.fixture
    def qualifier(self):
        """Create a TradeAlertQualifier."""
        from services.trading._qualification import TradeAlertQualifier

        tz = pytz.timezone("America/Los_Angeles")
        return TradeAlertQualifier({}, tz)

    def test_counts_levels_within_threshold(self, qualifier):
        """Should count levels within threshold distance."""
        levels = {
            "vwap": 6948.0,  # 2 pts away
            "poc": 6955.0,  # 5 pts away
            "settlement": 6990.0,  # 40 pts away
        }

        result = qualifier._count_nearby_levels(price=6950.0, levels=levels, threshold=10.0)

        assert result == 2  # vwap and poc are within 10 pts

    def test_counts_exact_price_match(self, qualifier):
        """Exact price match should be counted."""
        levels = {
            "vwap": 6950.0,  # 0 pts away
        }

        result = qualifier._count_nearby_levels(price=6950.0, levels=levels, threshold=5.0)

        assert result == 1

    def test_empty_levels_returns_zero(self, qualifier):
        """Empty levels dict should return 0."""
        levels = {}

        result = qualifier._count_nearby_levels(price=6950.0, levels=levels, threshold=10.0)

        assert result == 0

    def test_none_values_skipped(self, qualifier):
        """None level values should be skipped."""
        levels = {
            "vwap": 6948.0,
            "poc": None,
            "settlement": 6952.0,
        }

        result = qualifier._count_nearby_levels(price=6950.0, levels=levels, threshold=5.0)

        assert result == 2

    def test_all_levels_outside_threshold(self, qualifier):
        """All levels outside threshold should return 0."""
        levels = {
            "vwap": 6900.0,  # 50 pts away
            "poc": 7000.0,  # 50 pts away
        }

        result = qualifier._count_nearby_levels(price=6950.0, levels=levels, threshold=10.0)

        assert result == 0

    def test_boundary_exactly_at_threshold(self, qualifier):
        """Level exactly at threshold should be counted."""
        levels = {
            "vwap": 6960.0,  # Exactly 10 pts away
        }

        result = qualifier._count_nearby_levels(price=6950.0, levels=levels, threshold=10.0)

        assert result == 1
