"""
Unit tests for TradeMonitoringService.

Tests the trade monitoring logic including:
- Settlement (close all trades at market close)
- EOD risk close (close near-OTM options before expiry)
- Exit condition checking (stop loss, profit target, breakeven, trailing)
- EMA exit logic
- Peak P&L and drawdown tracking
- Pending trade triggers
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytz

# Skip if pydantic not installed (required by services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for trade_monitoring tests")

from options.types import OptionQuote
from services.trade_monitoring import (
    TradeMonitoringService,
)


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def base_config():
    """Base trading configuration for tests."""
    return {
        "timezone": "America/Los_Angeles",
        "market_close": "13:00",
        "eod_risk_close": {
            "enabled": True,
            "minutes_before_close": 1,
            "min_itm_points": 5.0,
        },
        "breakeven": {"enabled": True, "trigger_pct": 35, "lock_pct": 5},
        "trailing": {"enabled": False},
        "exit_on_loss_of_ema": {"ema": 8, "reclaim_minutes": 10},
    }


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    pool = MagicMock()
    pool.acquire = MagicMock()
    return pool


@pytest.fixture
def mock_trade_repo():
    """Mock TradeRepository."""
    repo = AsyncMock()
    repo.get_open_trades_by_ticker = AsyncMock(return_value=[])
    repo.get_pending_trades_by_ticker = AsyncMock(return_value=[])
    repo.get_live_trades_by_ticker = AsyncMock(return_value=[])
    repo.update_ema_reclaim_start = AsyncMock()
    repo.mark_ema_reclaimed = AsyncMock()
    repo.reset_ema_reclaim_start = AsyncMock()
    return repo


@pytest.fixture
def mock_pricing_service():
    """Mock OptionPricingService."""
    service = AsyncMock()
    return service


@pytest.fixture
def sample_option_quote():
    """Create a sample option quote."""
    return OptionQuote(
        option_type="call",
        strike=Decimal("6000"),
        underlying_price=Decimal("6010"),
        price=Decimal("15.00"),
        intrinsic=Decimal("10.00"),
        extrinsic=Decimal("5.00"),
        delta=Decimal("0.60"),
        minutes_to_expiry=60,
        source="test",
    )


@pytest.fixture
def sample_open_trade():
    """Create a sample open trade."""
    return {
        "id": uuid4(),
        "ticker": "SPX",
        "option_type": "call",
        "strike": Decimal("6000"),
        "entry_price": Decimal("5990"),
        "entry_option_price": Decimal("10.00"),
        "status": "open",
        "instrument_type": "option",
        "profit_target_pct": Decimal("50"),
        "stop_loss_pct": Decimal("30"),
        "breakeven_triggered": False,
        "peak_pnl_pct": Decimal("0"),
        "max_drawdown_pct": Decimal("0"),
        "target_mode": "option_pct",
        "trading_account": "Test",
    }


def create_service_with_mocks(config, mock_db_pool, mock_trade_repo, mock_pricing_service):
    """Create TradeMonitoringService with mocked dependencies."""
    # Create mock Repositories that returns mock_trade_repo for trades
    mock_repos = MagicMock()
    mock_repos.trades = mock_trade_repo
    mock_repos.levels = MagicMock()
    mock_repos.levels.get_level_price = AsyncMock(return_value=None)
    mock_repos.zones = MagicMock()
    mock_repos.zones.get_closest_zone = AsyncMock(return_value=None)
    mock_repos.conditions = MagicMock()
    mock_repos.conditions.get_condition = AsyncMock(return_value=None)

    mock_repos_class = MagicMock()
    mock_repos_class.create = MagicMock(return_value=mock_repos)

    with (
        patch("services.trade_monitoring.Repositories", mock_repos_class),
        patch(
            "services.trade_monitoring.OptionPricingService",
            return_value=mock_pricing_service,
        ),
        patch("services.trade_monitoring.log_info"),
        patch("services.trade_monitoring.log_debug"),
    ):
        service = TradeMonitoringService(mock_db_pool, config)
        service.repos = mock_repos
        service.trade_repo = mock_trade_repo
        service.pricing_service = mock_pricing_service
        return service


# =============================================================================
# Settlement Tests
# =============================================================================


class TestSettlement:
    """Tests for settlement logic - closing all trades at market close."""

    @pytest.mark.asyncio
    async def test_closes_all_trades_at_market_close(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_open_trade,
        sample_option_quote,
    ):
        """Should close all trades when at/after market close."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Set up open trades
        mock_trade_repo.get_open_trades_by_ticker.return_value = [sample_open_trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        # Mock time to be at market close (13:00 PT)
        tz = pytz.timezone("America/Los_Angeles")
        close_time = tz.localize(datetime(2026, 1, 6, 13, 0, 0))

        with patch.object(service, "_now", return_value=close_time):
            result = await service.check_open_trades("SPX", 6010.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "settlement"
        assert result.exits[0].trade_id == sample_open_trade["id"]

    @pytest.mark.asyncio
    async def test_closes_all_trades_after_market_close(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_open_trade,
        sample_option_quote,
    ):
        """Should close all trades when after market close."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        mock_trade_repo.get_open_trades_by_ticker.return_value = [sample_open_trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        # 13:30 PT - 30 minutes after close
        tz = pytz.timezone("America/Los_Angeles")
        after_close = tz.localize(datetime(2026, 1, 6, 13, 30, 0))

        with patch.object(service, "_now", return_value=after_close):
            result = await service.check_open_trades("SPX", 6010.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "settlement"

    @pytest.mark.asyncio
    async def test_settlement_returns_early_no_further_checks(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_open_trade,
        sample_option_quote,
    ):
        """Settlement should return immediately without other exit checks."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Trade that would hit stop loss
        trade = {**sample_open_trade, "stop_loss_pct": Decimal("10")}
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]
        mock_pricing_service.get_option_quote.return_value = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("5950"),
            price=Decimal("1.00"),  # Would be -90% P&L
            intrinsic=Decimal("0"),
            extrinsic=Decimal("1.00"),
            delta=Decimal("0.10"),
            minutes_to_expiry=0,
            source="test",
        )

        tz = pytz.timezone("America/Los_Angeles")
        close_time = tz.localize(datetime(2026, 1, 6, 13, 0, 0))

        with patch.object(service, "_now", return_value=close_time):
            result = await service.check_open_trades("SPX", 5950.0)

        # Should be settlement, not stop_loss
        assert len(result.exits) == 1
        assert result.exits[0].reason == "settlement"

    @pytest.mark.asyncio
    async def test_no_settlement_before_close(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_open_trade,
        sample_option_quote,
    ):
        """Should not trigger settlement before market close."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        mock_trade_repo.get_open_trades_by_ticker.return_value = [sample_open_trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        # 12:59 PT - 1 minute before close
        tz = pytz.timezone("America/Los_Angeles")
        before_close = tz.localize(datetime(2026, 1, 6, 12, 59, 0))

        with patch.object(service, "_now", return_value=before_close):
            result = await service.check_open_trades("SPX", 6010.0)

        # No settlement exits (may have other exits but not settlement)
        settlement_exits = [e for e in result.exits if e.reason == "settlement"]
        assert len(settlement_exits) == 0


# =============================================================================
# EOD Risk Close Tests
# =============================================================================


class TestEODRiskClose:
    """Tests for EOD risk close - closing near-OTM options before expiry."""

    @pytest.mark.asyncio
    async def test_closes_near_otm_call_before_close(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_option_quote,
    ):
        """Should close call option that's not sufficiently ITM."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Call at 6000 strike, SPX at 6002 (only 2 pts ITM, need 5)
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        # 12:59 PT - within 1 minute of close
        tz = pytz.timezone("America/Los_Angeles")
        near_close = tz.localize(datetime(2026, 1, 6, 12, 59, 30))

        with patch.object(service, "_now", return_value=near_close):
            result = await service.check_open_trades("SPX", 6002.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "eod_risk"

    @pytest.mark.asyncio
    async def test_closes_near_otm_put_before_close(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_option_quote,
    ):
        """Should close put option that's not sufficiently ITM."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Put at 6000 strike, SPX at 5998 (only 2 pts ITM, need 5)
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "put",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        tz = pytz.timezone("America/Los_Angeles")
        near_close = tz.localize(datetime(2026, 1, 6, 12, 59, 30))

        with patch.object(service, "_now", return_value=near_close):
            result = await service.check_open_trades("SPX", 5998.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "eod_risk"

    @pytest.mark.asyncio
    async def test_keeps_sufficiently_itm_call(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_option_quote,
    ):
        """Should keep call option that's sufficiently ITM."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Call at 6000 strike, SPX at 6010 (10 pts ITM, need 5)
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        tz = pytz.timezone("America/Los_Angeles")
        near_close = tz.localize(datetime(2026, 1, 6, 12, 59, 30))

        with patch.object(service, "_now", return_value=near_close):
            result = await service.check_open_trades("SPX", 6010.0)

        # No EOD risk exits
        eod_exits = [e for e in result.exits if e.reason == "eod_risk"]
        assert len(eod_exits) == 0

    @pytest.mark.asyncio
    async def test_eod_risk_disabled(
        self,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_option_quote,
    ):
        """Should not close near-OTM when EOD risk is disabled."""
        config = {
            "timezone": "America/Los_Angeles",
            "market_close": "13:00",
            "eod_risk_close": {"enabled": False},
        }
        service = create_service_with_mocks(
            config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        tz = pytz.timezone("America/Los_Angeles")
        near_close = tz.localize(datetime(2026, 1, 6, 12, 59, 30))

        with patch.object(service, "_now", return_value=near_close):
            result = await service.check_open_trades("SPX", 6002.0)

        eod_exits = [e for e in result.exits if e.reason == "eod_risk"]
        assert len(eod_exits) == 0

    @pytest.mark.asyncio
    async def test_eod_risk_not_triggered_too_early(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_option_quote,
    ):
        """Should not trigger EOD risk close too early."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        # 12:55 PT - more than 1 minute before close
        tz = pytz.timezone("America/Los_Angeles")
        early_time = tz.localize(datetime(2026, 1, 6, 12, 55, 0))

        with patch.object(service, "_now", return_value=early_time):
            result = await service.check_open_trades("SPX", 6002.0)

        eod_exits = [e for e in result.exits if e.reason == "eod_risk"]
        assert len(eod_exits) == 0


# =============================================================================
# Exit Condition Tests (Option % Mode)
# =============================================================================


class TestOptionPctExits:
    """Tests for option percentage based exits."""

    @pytest.mark.asyncio
    async def test_profit_target_hit(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should exit when profit target is hit."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Entry at $10, current at $16 = +60% (target is 50%)
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": Decimal("50"),
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6030"),
            price=Decimal("16.00"),  # +60% from $10
            intrinsic=Decimal("30"),
            extrinsic=Decimal("1.00"),
            delta=Decimal("0.80"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 6030.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "target"

    @pytest.mark.asyncio
    async def test_stop_loss_hit(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should exit when stop loss is hit."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Entry at $10, current at $6 = -40% (stop is 30%)
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": Decimal("50"),
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("5970"),
            price=Decimal("6.00"),  # -40% from $10
            intrinsic=Decimal("0"),
            extrinsic=Decimal("6.00"),
            delta=Decimal("0.30"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 5970.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"

    @pytest.mark.asyncio
    async def test_no_exit_between_levels(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should not exit when P&L is between stop and target."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Entry at $10, current at $12 = +20% (between -30% stop and +50% target)
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": Decimal("50"),
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6010"),
            price=Decimal("12.00"),  # +20% from $10
            intrinsic=Decimal("10"),
            extrinsic=Decimal("2.00"),
            delta=Decimal("0.60"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 6010.0)

        assert len(result.exits) == 0


# =============================================================================
# Breakeven Tests
# =============================================================================


class TestBreakeven:
    """Tests for breakeven trigger and exit logic."""

    @pytest.mark.asyncio
    async def test_breakeven_triggers_at_threshold(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should trigger breakeven when P&L exceeds threshold."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Entry at $10, current at $14 = +40% (trigger is 35%)
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,  # No fixed target (runner mode)
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6020"),
            price=Decimal("14.00"),  # +40% from $10
            intrinsic=Decimal("20"),
            extrinsic=Decimal("1.00"),
            delta=Decimal("0.70"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 6020.0)

        assert trade["id"] in result.breakeven_triggers
        assert len(result.exits) == 0  # Should not exit yet

    @pytest.mark.asyncio
    async def test_breakeven_exit_after_trigger(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should exit at breakeven stop after trigger."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Entry at $10, current at $10.30 = +3% (but breakeven is triggered, lock is 5%)
        # With lock_pct=5, breakeven stop is at -5%
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": True,  # Already triggered
            "peak_pnl_pct": Decimal("45"),  # Was up 45%
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        # P&L dropped below lock_pct (5%), so should exit
        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("5995"),
            price=Decimal("9.40"),  # -6% from $10 (below -5% lock)
            intrinsic=Decimal("0"),
            extrinsic=Decimal("9.40"),
            delta=Decimal("0.45"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 5995.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "breakeven"


# =============================================================================
# Trailing Stop Tests
# =============================================================================


class TestTrailingStop:
    """Tests for trailing stop logic."""

    @pytest.mark.asyncio
    async def test_trailing_stop_triggers_on_pullback(
        self,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should trigger trailing stop when P&L drops from peak."""
        config = {
            "timezone": "America/Los_Angeles",
            "market_close": "13:00",
            "eod_risk_close": {"enabled": False},
            "breakeven": {"enabled": False},
            "trailing": {"enabled": True, "trigger_pct": 30, "trail_pct": 15},
        }
        service = create_service_with_mocks(
            config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Peak was 50%, trail is 15%, so stop is at 35%
        # Current is 30%, which is below 35%
        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("50"),  # Peak was +50%
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6015"),
            price=Decimal("13.00"),  # +30% from $10 (below 35% trailing stop)
            intrinsic=Decimal("15"),
            extrinsic=Decimal("0.50"),
            delta=Decimal("0.65"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 6015.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "trailing_stop"


# =============================================================================
# Peak P&L and Drawdown Tracking Tests
# =============================================================================


class TestPeakPnLTracking:
    """Tests for peak P&L tracking."""

    @pytest.mark.asyncio
    async def test_updates_peak_pnl_on_new_high(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should update peak P&L when P&L exceeds previous peak."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": Decimal("100"),  # High target to avoid exit
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("10"),  # Previous peak was 10%
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6015"),
            price=Decimal("12.50"),  # +25% (new peak)
            intrinsic=Decimal("15"),
            extrinsic=Decimal("0.50"),
            delta=Decimal("0.65"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 6015.0)

        assert len(result.peak_pnl_updates) == 1
        assert result.peak_pnl_updates[0][0] == trade["id"]
        assert float(result.peak_pnl_updates[0][1]) == pytest.approx(25.0, rel=0.1)


class TestDrawdownTracking:
    """Tests for max drawdown tracking."""

    @pytest.mark.asyncio
    async def test_updates_drawdown_on_new_low(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should update max drawdown when P&L is worse than previous."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": Decimal("50"),
            "stop_loss_pct": Decimal("50"),  # Wide stop to avoid exit
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "max_drawdown_pct": Decimal("-10"),  # Previous worst was -10%
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("5985"),
            price=Decimal("8.00"),  # -20% (new worst)
            intrinsic=Decimal("0"),
            extrinsic=Decimal("8.00"),
            delta=Decimal("0.40"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 5985.0)

        assert len(result.max_drawdown_updates) == 1
        assert result.max_drawdown_updates[0][0] == trade["id"]
        assert float(result.max_drawdown_updates[0][1]) == pytest.approx(-20.0, rel=0.1)


# =============================================================================
# SPX Price Mode Tests
# =============================================================================


class TestSPXPriceMode:
    """Tests for SPX price based exits."""

    @pytest.mark.asyncio
    async def test_call_hits_spx_target(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """CALL should exit when SPX rises above target."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "spx_price",  # SPX price mode
            "spx_profit_target": Decimal("6020"),
            "spx_stop_loss": Decimal("5980"),
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6025"),
            price=Decimal("28.00"),
            intrinsic=Decimal("25"),
            extrinsic=Decimal("3.00"),
            delta=Decimal("0.85"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 6025.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "spx_target"

    @pytest.mark.asyncio
    async def test_call_hits_spx_stop(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """CALL should exit when SPX falls below stop."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "spx_price",
            "spx_profit_target": Decimal("6020"),
            "spx_stop_loss": Decimal("5980"),
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("5975"),
            price=Decimal("3.00"),
            intrinsic=Decimal("0"),
            extrinsic=Decimal("3.00"),
            delta=Decimal("0.25"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 5975.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "spx_stop"

    @pytest.mark.asyncio
    async def test_put_hits_spx_target(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """PUT should exit when SPX falls below target."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "put",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("30"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "spx_price",
            "spx_profit_target": Decimal("5980"),  # Target is below for puts
            "spx_stop_loss": Decimal("6020"),  # Stop is above for puts
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="put",
            strike=Decimal("6000"),
            underlying_price=Decimal("5975"),
            price=Decimal("28.00"),
            intrinsic=Decimal("25"),
            extrinsic=Decimal("3.00"),
            delta=Decimal("-0.85"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 5975.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "spx_target"


# =============================================================================
# Option Price Level Exits Tests
# =============================================================================


class TestOptionPriceExits:
    """Tests for option price level exits (stop_loss_option_price, profit_target_option_price)."""

    @pytest.mark.asyncio
    async def test_option_price_stop_hit(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should exit when option price hits stop level."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("50"),
            "stop_loss_option_price": Decimal("7.00"),  # Option price stop
            "profit_target_option_price": None,
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("5990"),
            price=Decimal("6.50"),  # Below $7 stop
            intrinsic=Decimal("0"),
            extrinsic=Decimal("6.50"),
            delta=Decimal("0.40"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 5990.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "option_price_stop"

    @pytest.mark.asyncio
    async def test_option_price_target_hit(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should exit when option price hits target level."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        trade = {
            "id": uuid4(),
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("10.00"),
            "instrument_type": "option",
            "profit_target_pct": None,
            "stop_loss_pct": Decimal("50"),
            "stop_loss_option_price": None,
            "profit_target_option_price": Decimal("15.00"),  # Option price target
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        exit_quote = OptionQuote(
            option_type="call",
            strike=Decimal("6000"),
            underlying_price=Decimal("6020"),
            price=Decimal("16.00"),  # Above $15 target
            intrinsic=Decimal("20"),
            extrinsic=Decimal("1.00"),
            delta=Decimal("0.75"),
            minutes_to_expiry=120,
            source="test",
        )
        mock_pricing_service.get_option_quote.return_value = exit_quote

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 6020.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "option_price_target"


# =============================================================================
# Futures Support Tests
# =============================================================================


class TestFuturesSupport:
    """Tests for futures instrument type."""

    @pytest.mark.asyncio
    async def test_futures_pnl_calculation(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should calculate P&L from underlying price for futures."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Futures trade: entry at 6000, current at 6030 = +0.5%
        trade = {
            "id": uuid4(),
            "ticker": "MES1!",
            "direction": "bullish",
            "entry_price": Decimal("6000"),
            "instrument_type": "future",
            "contract_multiplier": 5,
            "profit_target_pct": Decimal("1"),  # 1% target
            "stop_loss_pct": Decimal("0.5"),  # 0.5% stop
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("MES1!", 6030.0)

        # Should not have called get_option_quote for futures
        mock_pricing_service.get_option_quote.assert_not_called()

        # P&L is +0.5%, below 1% target, so no exit
        assert len(result.exits) == 0

    @pytest.mark.asyncio
    async def test_futures_hits_target(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Futures should exit when P&L hits target."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Entry at 6000, current at 6070 = +1.17%
        trade = {
            "id": uuid4(),
            "ticker": "MES1!",
            "direction": "bullish",
            "entry_price": Decimal("6000"),
            "instrument_type": "future",
            "contract_multiplier": 5,
            "profit_target_pct": Decimal("1"),  # 1% target
            "stop_loss_pct": Decimal("0.5"),
            "breakeven_triggered": False,
            "peak_pnl_pct": Decimal("0"),
            "target_mode": "option_pct",
            "trading_account": "Test",
        }
        mock_trade_repo.get_open_trades_by_ticker.return_value = [trade]

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("MES1!", 6070.0)

        assert len(result.exits) == 1
        assert result.exits[0].reason == "target"


# =============================================================================
# Pending Trade Tests
# =============================================================================


class TestPendingTrades:
    """Tests for check_pending_trades()."""

    @pytest.mark.asyncio
    async def test_bullish_limit_triggers_on_price_fall(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Bullish limit order should trigger when price falls to limit."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        pending = {
            "id": uuid4(),
            "ticker": "SPX",
            "direction": "bullish",
            "limit_price": Decimal("6000"),
            "entry_price_mode": "limit_spx",
            "trade_alert_qualification_id": uuid4(),
        }
        mock_trade_repo.get_pending_trades_by_ticker.return_value = [pending]

        # Mock DB for confidence lookup
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"trade_alert_id": uuid4()})
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_conn

        result = await service.check_pending_trades("SPX", 5995.0)  # Below 6000 limit

        assert len(result) == 1
        assert result[0].trigger_price == 5995.0

    @pytest.mark.asyncio
    async def test_bearish_limit_triggers_on_price_rise(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Bearish limit order should trigger when price rises to limit."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        pending = {
            "id": uuid4(),
            "ticker": "SPX",
            "direction": "bearish",
            "limit_price": Decimal("6000"),
            "entry_price_mode": "limit_spx",
            "trade_alert_qualification_id": uuid4(),
        }
        mock_trade_repo.get_pending_trades_by_ticker.return_value = [pending]

        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"trade_alert_id": uuid4()})
        mock_db_pool.acquire.return_value.__aenter__.return_value = mock_conn

        result = await service.check_pending_trades("SPX", 6005.0)  # Above 6000 limit

        assert len(result) == 1
        assert result[0].trigger_price == 6005.0

    @pytest.mark.asyncio
    async def test_limit_not_triggered_wrong_direction(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Limit should not trigger if price moves wrong direction."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        # Bullish limit at 6000, but price is above
        pending = {
            "id": uuid4(),
            "ticker": "SPX",
            "direction": "bullish",
            "limit_price": Decimal("6000"),
            "entry_price_mode": "limit_spx",
        }
        mock_trade_repo.get_pending_trades_by_ticker.return_value = [pending]

        result = await service.check_pending_trades("SPX", 6010.0)  # Above limit

        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_empty_pending_trades(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should handle empty pending trades list."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        mock_trade_repo.get_pending_trades_by_ticker.return_value = []

        result = await service.check_pending_trades("SPX", 6000.0)

        assert result == []


# =============================================================================
# Edge Cases
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    @pytest.mark.asyncio
    async def test_empty_open_trades(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
    ):
        """Should handle empty open trades list."""
        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        mock_trade_repo.get_open_trades_by_ticker.return_value = []

        tz = pytz.timezone("America/Los_Angeles")
        trading_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))

        with patch.object(service, "_now", return_value=trading_time):
            result = await service.check_open_trades("SPX", 6000.0)

        assert result.exits == []
        assert result.breakeven_triggers == []
        assert result.peak_pnl_updates == []

    @pytest.mark.asyncio
    async def test_historical_context_uses_simulation_time(
        self,
        base_config,
        mock_db_pool,
        mock_trade_repo,
        mock_pricing_service,
        sample_open_trade,
        sample_option_quote,
    ):
        """Should use historical_context.current_time for time checks."""
        from core.historical_time_context import HistoricalTimeContext

        service = create_service_with_mocks(
            base_config, mock_db_pool, mock_trade_repo, mock_pricing_service
        )

        mock_trade_repo.get_open_trades_by_ticker.return_value = [sample_open_trade]
        mock_pricing_service.get_option_quote.return_value = sample_option_quote

        # Current time is 10 AM, but historical context is at 1 PM (settlement)
        tz = pytz.timezone("America/Los_Angeles")
        current_time = tz.localize(datetime(2026, 1, 6, 10, 0, 0))
        historical_time = tz.localize(datetime(2026, 1, 6, 13, 0, 0))

        context = HistoricalTimeContext(current_time=historical_time)

        with patch.object(service, "_now", return_value=current_time):
            result = await service.check_open_trades("SPX", 6010.0, historical_context=context)

        # Should trigger settlement based on historical time
        assert len(result.exits) == 1
        assert result.exits[0].reason == "settlement"
