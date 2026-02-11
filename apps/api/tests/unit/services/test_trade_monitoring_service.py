"""
Unit tests for TradeMonitoringService.

Tests exit condition checking including:
- EMA exit with reclaim window (new state machine)
- Breakeven trigger and exit
- Priority of exits

EMA Exit State Machine:
1. Trade opens on RIGHT side (or has reclaimed) → monitor for LOSS
2. Trade opens on WRONG side → monitor for RECLAIM
3. RECLAIM: price crosses to right side → start timer → held for X min → reclaimed
4. LOSS: price crosses loss_buffer past EMA to wrong side → exit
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
    repos.trades.clear_ema_reclaim_start = AsyncMock()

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
    mock_context.levels = None  # No pre-loaded levels = live mode
    return mock_context


# =============================================================================
# Test: EMA Exit with new state machine
# =============================================================================


class TestEmaExitWithEma:
    """
    Test EMA exit when trade HAS the EMA (opened on right side).

    When trade has EMA, it monitors for LOSS:
    - If price crosses loss_buffer past EMA → exit
    """

    @pytest.fixture
    def trade_with_ema_long(self):
        """Create a LONG trade that HAS the EMA (opened above EMA)."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6955.00"),  # Opened above EMA
            "ema_at_open": Decimal("6950.00"),  # EMA was at 6950 (entry > ema_at_open)
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {
                "stop_loss_points": 15.0,  # 15 points against the trade
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 8,
                    "reclaim_minutes": 10,
                    "loss_buffer_points": 3.0,
                },
            },
        }

    @pytest.mark.asyncio
    async def test_long_above_ema_no_exit(
        self, monitoring_service, mock_repos, trade_with_ema_long
    ):
        """Long trade above EMA should not trigger exit."""
        trade = trade_with_ema_long
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        # Mock EMA level lookup (live mode uses database)
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None  # Live mode

        current_price = 6960.0  # Well above EMA

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_long_slightly_below_ema_no_exit(
        self, monitoring_service, mock_repos, trade_with_ema_long
    ):
        """Long trade slightly below EMA (within buffer) should not exit."""
        trade = trade_with_ema_long
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6948.0  # 2 pts below EMA (within 3pt buffer)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_long_below_buffer_triggers_exit(
        self, monitoring_service, mock_repos, trade_with_ema_long
    ):
        """Long trade crossing loss buffer should trigger EMA exit."""
        trade = trade_with_ema_long
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6946.0  # 4 pts below EMA (beyond 3pt buffer)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "lost_ema"


class TestEmaExitNeedsReclaim:
    """
    Test EMA exit when trade NEEDS to reclaim the EMA (opened on wrong side).

    When trade needs reclaim:
    - If price crosses to right side → start reclaim window
    - If held for reclaim_minutes → reclaimed (now monitor for loss)
    - If drops back to wrong side → reclaim failed (reset)
    """

    @pytest.fixture
    def trade_needs_reclaim_long(self):
        """Create a LONG trade that NEEDS to reclaim (opened below EMA)."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6945.00"),  # Opened below EMA
            "ema_at_open": Decimal("6950.00"),  # EMA was at 6950 (entry < ema_at_open)
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {
                "stop_loss_points": 15.0,  # 15 points against the trade
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 8,
                    "reclaim_minutes": 10,
                    "loss_buffer_points": 3.0,
                },
            },
        }

    @pytest.mark.asyncio
    async def test_long_crosses_above_starts_reclaim_window(
        self, monitoring_service, mock_repos, trade_needs_reclaim_long
    ):
        """Long trade crossing above EMA should start reclaim window."""
        trade = trade_needs_reclaim_long
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6955.0  # Crossed above EMA

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0
        mock_repos.trades.start_ema_reclaim_window.assert_called_once()

    @pytest.mark.asyncio
    async def test_long_held_above_confirms_reclaim(
        self, monitoring_service, mock_repos, trade_needs_reclaim_long
    ):
        """Long trade held above EMA for reclaim_minutes should confirm reclaim."""
        trade = trade_needs_reclaim_long
        pt_tz = pytz.timezone("America/Los_Angeles")

        # Set reclaim window started 11 minutes ago (window is 10 min)
        reclaim_start = pt_tz.localize(datetime(2026, 1, 23, 9, 49, 0))
        trade["ema_reclaim_start"] = reclaim_start

        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6955.0  # Still above EMA

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0
        mock_repos.trades.mark_ema_reclaimed.assert_called_once()

    @pytest.mark.asyncio
    async def test_long_drops_back_fails_reclaim(
        self, monitoring_service, mock_repos, trade_needs_reclaim_long
    ):
        """Long trade dropping back below EMA during reclaim window should fail."""
        trade = trade_needs_reclaim_long
        pt_tz = pytz.timezone("America/Los_Angeles")

        # Set reclaim window started 5 minutes ago (still within window)
        reclaim_start = pt_tz.localize(datetime(2026, 1, 23, 9, 55, 0))
        trade["ema_reclaim_start"] = reclaim_start

        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6948.0  # Dropped back below EMA

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0
        mock_repos.trades.clear_ema_reclaim_start.assert_called_once()


class TestBreakevenStopAndEmaInteraction:
    """
    Test interaction between breakeven stop (at entry) and EMA exit.
    When breakeven is active (stop_loss_points=0), the stop fires before EMA check.
    """

    @pytest.fixture
    def trade_with_ema_and_breakeven(self):
        """Trade with both EMA exit and breakeven, where EMA is held.

        breakeven_triggered=True means stop was already moved to entry (stop_loss_points=0).
        """
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6949.00"),
            "ema_at_open": Decimal("6945.00"),  # Opened above EMA (has EMA)
            "status": "open",
            "breakeven_triggered": True,  # Breakeven already triggered
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0.17"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {
                "stop_loss_points": 0,  # Stop moved to entry (breakeven)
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
                    "loss_buffer_points": 3.0,
                },
            },
        }

    @pytest.mark.asyncio
    async def test_stop_loss_at_breakeven_fires_before_ema(
        self, monitoring_service, mock_repos, trade_with_ema_and_breakeven
    ):
        """When breakeven stop (at entry) is hit, it fires before EMA check."""
        trade = trade_with_ema_and_breakeven
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        # Price at 6946 < entry 6949, stop_loss_points=0 → stop at entry
        # Stop fires first with "breakeven" reason (EMA check never reached)
        current_price = 6946.0

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "breakeven"

    @pytest.mark.asyncio
    async def test_breakeven_exit_when_ema_ok(
        self, monitoring_service, mock_repos, trade_with_ema_and_breakeven
    ):
        """Stop loss at entry (breakeven) should trigger when price at entry and EMA is OK."""
        trade = trade_with_ema_and_breakeven
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6945.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        # Price at entry (6949), EMA at 6945 (price above EMA = OK)
        # stop_loss_points=0 means stop is at entry price, so this triggers
        current_price = 6949.0

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "breakeven"


# =============================================================================
# Test: SHORT Direction EMA Exit (NEW - addressing test coverage gap)
# =============================================================================


class TestShortEmaExitWithEma:
    """
    Test EMA exit for SHORT trades that HAVE the EMA (opened below EMA).

    For shorts:
    - Right side = below EMA
    - Wrong side = above EMA
    - Loss trigger = price rises above EMA + buffer
    """

    @pytest.fixture
    def trade_with_ema_short(self):
        """Create a SHORT trade that HAS the EMA (opened below EMA)."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "short",
            "entry_price": Decimal("6945.00"),  # Opened below EMA
            "ema_at_open": Decimal("6950.00"),  # EMA was at 6950 (entry < ema_at_open)
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {
                "stop_loss_points": 15.0,  # 15 points against the trade
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 8,
                    "reclaim_minutes": 10,
                    "loss_buffer_points": 3.0,
                },
            },
        }

    @pytest.mark.asyncio
    async def test_short_below_ema_no_exit(
        self, monitoring_service, mock_repos, trade_with_ema_short
    ):
        """Short trade below EMA should not trigger exit."""
        trade = trade_with_ema_short
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        # Mock EMA level lookup (live mode uses database)
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None  # Live mode

        current_price = 6940.0  # Well below EMA (good for short)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_short_slightly_above_ema_no_exit(
        self, monitoring_service, mock_repos, trade_with_ema_short
    ):
        """Short trade slightly above EMA (within buffer) should not exit."""
        trade = trade_with_ema_short
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6952.0  # 2 pts above EMA (within 3pt buffer)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_short_above_buffer_triggers_exit(
        self, monitoring_service, mock_repos, trade_with_ema_short
    ):
        """Short trade crossing above EMA + buffer should trigger EMA exit."""
        trade = trade_with_ema_short
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6954.0  # 4 pts above EMA (beyond 3pt buffer)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "lost_ema"


class TestShortEmaExitNeedsReclaim:
    """
    Test EMA exit for SHORT trades that NEED to reclaim (opened above EMA).

    For shorts opening above EMA:
    - Need to reclaim by crossing below EMA
    - Reclaim confirmed after holding below for reclaim_minutes
    - Reclaim fails if price rises back above EMA during window
    """

    @pytest.fixture
    def trade_needs_reclaim_short(self):
        """Create a SHORT trade that NEEDS to reclaim (opened above EMA)."""
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "short",
            "entry_price": Decimal("6955.00"),  # Opened above EMA
            "ema_at_open": Decimal("6950.00"),  # EMA was at 6950 (entry > ema_at_open)
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {
                "stop_loss_points": 15.0,  # 15 points against the trade
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 8,
                    "reclaim_minutes": 10,
                    "loss_buffer_points": 3.0,
                },
            },
        }

    @pytest.mark.asyncio
    async def test_short_crosses_below_starts_reclaim_window(
        self, monitoring_service, mock_repos, trade_needs_reclaim_short
    ):
        """Short trade crossing below EMA should start reclaim window."""
        trade = trade_needs_reclaim_short
        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6945.0  # Crossed below EMA (right side for short)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0
        mock_repos.trades.start_ema_reclaim_window.assert_called_once()

    @pytest.mark.asyncio
    async def test_short_held_below_confirms_reclaim(
        self, monitoring_service, mock_repos, trade_needs_reclaim_short
    ):
        """Short trade held below EMA for reclaim_minutes should confirm reclaim."""
        trade = trade_needs_reclaim_short
        pt_tz = pytz.timezone("America/Los_Angeles")

        # Set reclaim window started 11 minutes ago (window is 10 min)
        reclaim_start = pt_tz.localize(datetime(2026, 1, 23, 9, 49, 0))
        trade["ema_reclaim_start"] = reclaim_start

        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6945.0  # Still below EMA (right side for short)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0
        mock_repos.trades.mark_ema_reclaimed.assert_called_once()

    @pytest.mark.asyncio
    async def test_short_drops_back_fails_reclaim(
        self, monitoring_service, mock_repos, trade_needs_reclaim_short
    ):
        """Short trade rising back above EMA during reclaim window should fail."""
        trade = trade_needs_reclaim_short
        pt_tz = pytz.timezone("America/Los_Angeles")

        # Set reclaim window started 5 minutes ago (still within window)
        reclaim_start = pt_tz.localize(datetime(2026, 1, 23, 9, 55, 0))
        trade["ema_reclaim_start"] = reclaim_start

        mock_repos.trades.get_open_trades_by_ticker.return_value = [trade]
        mock_repos.levels.get_level_by_name.return_value = {"price": 6950.0}

        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        mock_time_context.levels = None

        current_price = 6952.0  # Rose back above EMA (wrong side for short)

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=current_price,
                time_context=mock_time_context,
            )

        assert len(result.exits) == 0
        mock_repos.trades.clear_ema_reclaim_start.assert_called_once()


# =============================================================================
# Test: EOD Close with extended hours
# =============================================================================


class TestEodCloseExtendedHours:
    """
    Test EOD close behavior with close_trades_at_end_of_rth.

    RTH (default): EOD close at 12:59 PT (1 min before market close)
    close_trades_at_end_of_rth=False: NO EOD close — trades carry over between days.
    """

    @pytest.fixture
    def open_trade(self):
        """A simple open trade for EOD close tests (opened during RTH)."""
        pt_tz = pytz.timezone("America/Los_Angeles")
        return {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6950.00"),
            "opened_at": pt_tz.localize(
                datetime(2026, 1, 5, 10, 30, 0)
            ),  # 10:30 AM PT (during RTH)
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {"stop_loss_points": 15.0},
        }

    @pytest.mark.asyncio
    async def test_rth_eod_close_at_1259(self, monitoring_service, mock_repos, open_trade):
        """RTH mode: trade should EOD-close at 12:59 PT."""
        mock_repos.trades.get_open_trades_by_ticker.return_value = [open_trade]

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 5, 12, 59, 0))
        mock_time_context.levels = None

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=6960.0,
                time_context=mock_time_context,
                close_trades_at_end_of_rth=True,
            )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "eod_close"

    @pytest.mark.asyncio
    async def test_rth_eod_skips_extended_hours_trade(self, monitoring_service, mock_repos):
        """RTH mode: trade opened during extended hours (after EOD) should NOT be EOD-closed."""
        pt_tz = pytz.timezone("America/Los_Angeles")
        ext_hours_trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6950.00"),
            "opened_at": pt_tz.localize(datetime(2026, 1, 5, 13, 5, 0)),  # 13:05 PT (after EOD)
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {"stop_loss_points": 15.0},
        }
        mock_repos.trades.get_open_trades_by_ticker.return_value = [ext_hours_trade]

        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 5, 13, 10, 0))
        mock_time_context.levels = None

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=6960.0,
                time_context=mock_time_context,
                close_trades_at_end_of_rth=True,
            )

        # Extended hours trade should NOT be EOD-closed
        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_rth_eod_closes_rth_trade_but_not_extended(self, monitoring_service, mock_repos):
        """RTH mode: at EOD, close RTH trades but leave extended hours trades open."""
        pt_tz = pytz.timezone("America/Los_Angeles")
        rth_trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6950.00"),
            "opened_at": pt_tz.localize(datetime(2026, 1, 5, 10, 30, 0)),  # 10:30 PT (RTH)
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {"stop_loss_points": 15.0},
        }
        ext_trade = {
            "id": uuid4(),
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6955.00"),
            "opened_at": pt_tz.localize(datetime(2026, 1, 5, 13, 5, 0)),  # 13:05 PT (extended)
            "status": "open",
            "breakeven_triggered": False,
            "ema_reclaimed": False,
            "ema_reclaim_start": None,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("0"),
            "exit_settings": {"stop_loss_points": 15.0},
        }
        mock_repos.trades.get_open_trades_by_ticker.return_value = [rth_trade, ext_trade]

        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 5, 13, 10, 0))
        mock_time_context.levels = None

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=6960.0,
                time_context=mock_time_context,
                close_trades_at_end_of_rth=True,
            )

        # Only the RTH trade should be EOD-closed
        assert len(result.exits) == 1
        assert result.exits[0].trade_id == rth_trade["id"]
        assert result.exits[0].reason == "eod_close"

    @pytest.mark.asyncio
    async def test_extended_no_eod_close_at_1259(self, monitoring_service, mock_repos, open_trade):
        """Extended hours: trade should NOT EOD-close at 12:59 PT."""
        mock_repos.trades.get_open_trades_by_ticker.return_value = [open_trade]

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 5, 12, 59, 0))
        mock_time_context.levels = None

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=6960.0,
                time_context=mock_time_context,
                close_trades_at_end_of_rth=False,
            )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_extended_no_eod_close_at_1414(self, monitoring_service, mock_repos, open_trade):
        """Extended hours: trade should NOT EOD-close at 14:14 PT — no EOD concept."""
        mock_repos.trades.get_open_trades_by_ticker.return_value = [open_trade]

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 5, 14, 14, 0))
        mock_time_context.levels = None

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=6960.0,
                time_context=mock_time_context,
                close_trades_at_end_of_rth=False,
            )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_extended_no_eod_close_at_1600(self, monitoring_service, mock_repos, open_trade):
        """Extended hours: trade should NOT EOD-close at 16:00 PT — trades carry over."""
        mock_repos.trades.get_open_trades_by_ticker.return_value = [open_trade]

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 5, 16, 0, 0))
        mock_time_context.levels = None

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=6960.0,
                time_context=mock_time_context,
                close_trades_at_end_of_rth=False,
            )

        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_extended_stop_loss_still_triggers(
        self, monitoring_service, mock_repos, open_trade
    ):
        """Extended hours: stop loss must still trigger — only EOD close is disabled."""
        mock_repos.trades.get_open_trades_by_ticker.return_value = [open_trade]

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        # 14:00 PT — after RTH, during extended hours
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 5, 14, 0, 0))
        mock_time_context.levels = None

        # Price dropped 15 points below entry (stop_loss_points=15)
        stop_price = float(open_trade["entry_price"]) - 15.0

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=stop_price,
                time_context=mock_time_context,
                close_trades_at_end_of_rth=False,
            )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"

    @pytest.mark.asyncio
    async def test_extended_stop_loss_after_rth(self, monitoring_service, mock_repos, open_trade):
        """Extended hours: stop loss triggers even at 16:00 PT (after RTH close)."""
        mock_repos.trades.get_open_trades_by_ticker.return_value = [open_trade]

        pt_tz = pytz.timezone("America/Los_Angeles")
        mock_time_context = MagicMock()
        mock_time_context.current_time = pt_tz.localize(datetime(2026, 1, 5, 16, 0, 0))
        mock_time_context.levels = None

        # Price dropped well past stop
        stop_price = float(open_trade["entry_price"]) - 20.0

        with patch.object(monitoring_service, "_ema_initial_logged", set()):
            result = await monitoring_service.check_exits(
                ticker="MES1",
                current_price=stop_price,
                time_context=mock_time_context,
                close_trades_at_end_of_rth=False,
            )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"
