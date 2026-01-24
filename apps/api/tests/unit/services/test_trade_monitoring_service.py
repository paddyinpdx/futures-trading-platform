"""
Unit tests for TradeMonitoringService.

Tests exit condition checking including:
- EMA exit with reclaim window
- Breakeven trigger and exit
- Priority of exits (EMA exit should fire before breakeven exit)
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytz

# Skip if pydantic not installed (required by services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for trade_monitoring tests")

from schemas.system_config import SystemConfig
from services.trading.trade_monitoring_service import TradeMonitoringService


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def base_config():
    """Base trading configuration for tests (as SystemConfig)."""
    return SystemConfig(
        timezone="America/Los_Angeles",
        market_open="06:30",
        market_close="13:00",
    )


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
    repos.trades.start_ema_reclaim_window = AsyncMock()
    repos.trades.mark_ema_reclaimed = AsyncMock()

    # Mock levels repository
    repos.levels = AsyncMock()
    repos.levels.get_level_by_name = AsyncMock(return_value=None)

    # Mock trade_logs repository (for TradeLogger)
    repos.trade_logs = AsyncMock()
    repos.trade_logs.insert = AsyncMock(return_value=uuid4())

    return repos


@pytest.fixture
def monitoring_service(mock_db_pool, base_config, mock_repos):
    """Create TradeMonitoringService with mocked dependencies."""
    service = TradeMonitoringService(mock_db_pool, base_config)
    service.repos = mock_repos
    return service


@pytest.fixture
def market_hours_time_context():
    """TimeContext during market hours (10:00 AM PT) - required for exit checks."""
    pt_tz = pytz.timezone("America/Los_Angeles")
    mock_context = MagicMock()
    mock_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
    mock_context.get_level = MagicMock(return_value=None)
    return mock_context


# =============================================================================
# Test: EMA Exit Should Trigger Before Breakeven Exit
# =============================================================================


class TestEmaExitPriorityOverBreakeven:
    """
    Test that EMA exit triggers BEFORE breakeven exit.

    Scenario (from real trade 2026-01-23):
    - 7:25 AM: Open MES1 long @ 6949.00
    - 7:55 AM: Price reaches 6959, breakeven triggers (stop moved to entry)
    - 8:00 AM: Price drops below 8 EMA (EMA around 6950)
    - 8:10 AM: EMA reclaim window expires (10 min)
    - Expected: EMA exit triggers at 8:10, NOT breakeven exit at 8:33 when price returns to entry

    Bug found: EMA check was silently failing due to log_ema_tracking missing 'note' parameter.
    """

    @pytest.fixture
    def trade_with_ema_and_breakeven(self):
        """Create a trade with both EMA exit and breakeven enabled."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6949.00"),
            "status": "open",
            "breakeven_triggered": True,  # Breakeven already triggered
            "ema_reclaim_start": None,  # Not yet in reclaim window
            "peak_pnl_pct": Decimal("0.17"),  # Was up ~10 pts at peak
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {
                "stop_loss": {
                    "watch_ticker": "MES1",
                    "points_from_entry": -10,
                    "zone_above": 2.0,
                    "zone_below": 2.0,
                },
                "breakeven": {
                    "enabled": True,
                    "trigger_type": "points",
                    "trigger_value": 10.0,
                },
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 8,
                    "reclaim_minutes": 10,
                },
            },
        }

    @pytest.mark.asyncio
    async def test_ema_loss_starts_reclaim_window(
        self, monitoring_service, mock_repos, trade_with_ema_and_breakeven
    ):
        """When price drops below EMA, reclaim window should start (not immediate exit)."""
        trade = trade_with_ema_and_breakeven
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]

        # Set EMA at 6955 via time_context.get_level
        # Current price at 6952 (below EMA 6955, above entry 6949)
        # For long position: price < EMA means EMA is "lost" -> should start reclaim window
        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.get_level = MagicMock(return_value=6955.0)

        current_price = 6952.0  # Below EMA (6955), above entry (6949)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        # Should NOT exit yet - just start reclaim window
        assert len(result.exits) == 0
        # Should have called start_ema_reclaim_window
        mock_repos.trades.start_ema_reclaim_window.assert_called_once()

    @pytest.mark.asyncio
    async def test_ema_exit_triggers_after_reclaim_window_expires(
        self,
        monitoring_service,
        mock_repos,
        trade_with_ema_and_breakeven,
        market_hours_time_context,
    ):
        """When reclaim window expires, EMA exit should trigger (not breakeven)."""
        trade = trade_with_ema_and_breakeven
        pt_tz = pytz.timezone("America/Los_Angeles")

        # Set reclaim window started 11 minutes ago (window is 10 min)
        reclaim_start = pt_tz.localize(datetime(2026, 1, 23, 7, 49, 0))
        trade["ema_reclaim_start"] = reclaim_start

        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]

        # EMA at 6955, price at 6952 (still below EMA, above entry)
        mock_repos.levels.get_level_by_name.return_value = {"price": 6955.0}
        current_price = 6952.0

        # Create a mock time context with current_time 11 minutes after reclaim start
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 8, 0, 0))
        mock_time_context.get_level = MagicMock(return_value=6955.0)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        # Should exit due to EMA loss, NOT breakeven
        assert len(result.exits) == 1
        assert result.exits[0].reason == "lost_ema"

    @pytest.mark.asyncio
    async def test_breakeven_exit_only_when_price_returns_to_entry_and_ema_ok(
        self,
        monitoring_service,
        mock_repos,
        trade_with_ema_and_breakeven,
        market_hours_time_context,
    ):
        """Breakeven exit should only trigger if price returns to entry AND EMA is OK."""
        trade = trade_with_ema_and_breakeven
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]

        # EMA at 6945 (below entry), price at 6949 (at entry, ABOVE EMA)
        # This means price is on the right side of EMA, so EMA exit won't trigger
        mock_repos.levels.get_level_by_name.return_value = {"price": 6945.0}
        current_price = 6949.0  # At entry, breakeven active, P&L = 0

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=market_hours_time_context,
            )

        # Should exit due to breakeven (price at entry, EMA is OK)
        assert len(result.exits) == 1
        assert result.exits[0].reason == "breakeven_exit"


class TestEmaTrackingLogging:
    """Test that EMA tracking is properly logged."""

    @pytest.fixture
    def trade_with_ema_exit(self):
        """Create a trade with EMA exit enabled."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6949.00"),
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {
                "stop_loss": {
                    "watch_ticker": "MES1",
                    "points_from_entry": -10,
                    "zone_above": 2.0,
                    "zone_below": 2.0,
                },
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 8,
                    "reclaim_minutes": 10,
                },
            },
        }

    @pytest.mark.asyncio
    async def test_ema_tracking_logs_with_note_parameter(
        self, monitoring_service, mock_repos, trade_with_ema_exit
    ):
        """
        Verify log_ema_tracking is called successfully with note parameter.

        This test ensures the bug is fixed where log_ema_tracking didn't accept
        the 'note' parameter, causing a TypeError that was silently caught.
        """
        trade = trade_with_ema_exit
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]

        # Set EMA at 6955 via time_context.get_level
        # Current price at 6950 (below EMA for long)
        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.get_level = MagicMock(return_value=6955.0)

        current_price = 6950.0

        # Mock the trade logger to verify it's called
        with patch("services.trading.trade_monitoring_service.TradeLogger") as mock_logger_class:
            mock_logger = AsyncMock()
            mock_logger.log_ema_tracking = AsyncMock(return_value=uuid4())
            mock_logger_class.return_value = mock_logger

            with patch.object(monitoring_service, "_ema_initial_logged", set()):
                await monitoring_service.check_exits(
                    ticker="MES1",
                    current_price=current_price,
                    time_context=mock_time_context,
                )

            # Verify log_ema_tracking was called with note parameter
            mock_logger.log_ema_tracking.assert_called_once()
            call_kwargs = mock_logger.log_ema_tracking.call_args.kwargs
            assert "note" in call_kwargs
            assert "EMA lost" in call_kwargs["note"]


class TestBreakevenTrigger:
    """Test breakeven trigger functionality."""

    @pytest.fixture
    def trade_with_breakeven(self):
        """Create a trade with breakeven enabled but not yet triggered."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6949.00"),
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {
                "stop_loss": {
                    "watch_ticker": "MES1",
                    "points_from_entry": -20,
                    "zone_above": 2.0,
                    "zone_below": 2.0,
                },
                "breakeven": {
                    "enabled": True,
                    "trigger_type": "points",
                    "trigger_value": 10.0,
                },
            },
        }

    @pytest.mark.asyncio
    async def test_breakeven_triggers_at_threshold(
        self, monitoring_service, mock_repos, trade_with_breakeven, market_hours_time_context
    ):
        """Breakeven should trigger when price reaches threshold."""
        trade = trade_with_breakeven
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]

        # Price up 10 pts from entry
        current_price = 6959.0  # 6949 + 10

        result = await monitoring_service.check_exits(
            ticker="MES1",
            current_price=current_price,
            time_context=market_hours_time_context,
        )

        # Should trigger breakeven (not exit)
        assert len(result.exits) == 0
        assert trade["id"] in result.breakeven_triggers

    @pytest.mark.asyncio
    async def test_breakeven_exit_at_entry_price(
        self, monitoring_service, mock_repos, trade_with_breakeven, market_hours_time_context
    ):
        """Breakeven exit should trigger when price returns to entry after breakeven is active."""
        trade = trade_with_breakeven
        trade["breakeven_triggered"] = True  # Already triggered
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]

        # Price at entry (P&L = 0)
        current_price = 6949.0

        result = await monitoring_service.check_exits(
            ticker="MES1",
            current_price=current_price,
            time_context=market_hours_time_context,
        )

        # Should exit at breakeven
        assert len(result.exits) == 1
        assert result.exits[0].reason == "breakeven_exit"
        assert result.exits[0].exit_underlying == Decimal("6949.00")
