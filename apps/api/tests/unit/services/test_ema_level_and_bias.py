"""
Unit tests for EMA level retrieval and directional bias calculation.

Tests cover:
- _get_ema_level: EMA level retrieval with fallback paths
- _calculate_directional_bias: Bias calculation from levels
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
# Test: _calculate_directional_bias
# =============================================================================


class TestCalculateDirectionalBias:
    """Test _calculate_directional_bias for bias calculation from levels."""

    @pytest.fixture
    def qualifier(self):
        """Create a TradeAlertQualifier with default config."""
        from services.trading._qualification import TradeAlertQualifier

        config = {
            "bias_levels": ["vwap", "poc", "settlement"],
            "bias_threshold": 0.6,
        }
        tz = pytz.timezone("America/Los_Angeles")
        return TradeAlertQualifier(config, tz)

    def test_bullish_bias_above_all_levels(self, qualifier):
        """Price above all bias levels should return bullish bias."""
        levels = {
            "vwap": 6940.0,
            "poc": 6935.0,
            "settlement": 6930.0,
        }

        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        assert result == "bullish"

    def test_bearish_bias_below_all_levels(self, qualifier):
        """Price below all bias levels should return bearish bias."""
        levels = {
            "vwap": 6960.0,
            "poc": 6965.0,
            "settlement": 6970.0,
        }

        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        assert result == "bearish"

    def test_neutral_when_mixed(self, qualifier):
        """Mixed position (not meeting threshold) should return None."""
        levels = {
            "vwap": 6950.0,  # Equal (not counted)
            "poc": 6945.0,  # Below (bullish)
            "settlement": 6955.0,  # Above (bearish)
        }

        # Price at 6950: above poc, below settlement, equal to vwap
        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        # 1 above, 1 below = 50% each, neither meets 60% threshold
        assert result is None

    def test_bullish_threshold_exactly_met(self, qualifier):
        """Exactly meeting threshold should return bias."""
        levels = {
            "vwap": 6940.0,  # Below (bullish)
            "poc": 6935.0,  # Below (bullish)
            "settlement": 6970.0,  # Above (bearish)
        }

        # Price at 6950: above 2, below 1 = 66.7% bullish
        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        assert result == "bullish"

    def test_bearish_threshold_exactly_met(self, qualifier):
        """Exactly meeting bearish threshold should return bearish."""
        levels = {
            "vwap": 6960.0,  # Above (bearish)
            "poc": 6965.0,  # Above (bearish)
            "settlement": 6930.0,  # Below (bullish)
        }

        # Price at 6950: below 2, above 1 = 66.7% bearish
        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        assert result == "bearish"

    def test_no_levels_returns_none(self, qualifier):
        """No levels should return None."""
        levels = {}

        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        assert result is None

    def test_missing_configured_levels_skipped(self, qualifier):
        """Missing levels in config should be skipped."""
        levels = {
            "vwap": 6940.0,  # Only has vwap
            # poc and settlement are missing
        }

        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        # Only 1 level, price above it = 100% bullish
        assert result == "bullish"

    def test_none_level_values_skipped(self, qualifier):
        """None level values should be skipped."""
        levels = {
            "vwap": 6940.0,
            "poc": None,  # None should be skipped
            "settlement": 6935.0,
        }

        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        # 2 levels with values, both below price = 100% bullish
        assert result == "bullish"

    def test_custom_bias_threshold(self):
        """Custom threshold should be respected."""
        from services.trading._qualification import TradeAlertQualifier

        config = {
            "bias_levels": ["vwap", "poc", "settlement"],
            "bias_threshold": 0.8,  # High threshold
        }
        tz = pytz.timezone("America/Los_Angeles")
        qualifier = TradeAlertQualifier(config, tz)

        levels = {
            "vwap": 6940.0,  # Below (bullish)
            "poc": 6935.0,  # Below (bullish)
            "settlement": 6970.0,  # Above (bearish)
        }

        # 66.7% bullish, but threshold is 80%
        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        assert result is None  # Doesn't meet 80% threshold

    def test_custom_bias_levels(self):
        """Custom bias levels should be used."""
        from services.trading._qualification import TradeAlertQualifier

        config = {
            "bias_levels": ["PrevHigh", "PrevLow"],  # Custom levels
            "bias_threshold": 0.6,
        }
        tz = pytz.timezone("America/Los_Angeles")
        qualifier = TradeAlertQualifier(config, tz)

        levels = {
            "vwap": 9999.0,  # Should be ignored
            "PrevHigh": 6940.0,  # Below (bullish)
            "PrevLow": 6935.0,  # Below (bullish)
        }

        result = qualifier._calculate_directional_bias(price=6950.0, levels=levels)

        assert result == "bullish"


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
