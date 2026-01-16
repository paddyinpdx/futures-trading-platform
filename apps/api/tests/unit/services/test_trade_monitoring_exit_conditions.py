"""
Unit tests for trade monitoring with exit_settings.

Tests the integration of condition-based exits in TradeMonitoringService.

Note: These tests require pydantic to be installed. They will be skipped
if pydantic is not available (e.g., when running from outside docker).
"""

import pytest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

# Skip all tests in this module if pydantic isn't available
pydantic = pytest.importorskip("pydantic", reason="pydantic required for trade_monitoring tests")

from services.trade_monitoring import TradeMonitoringService


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_db_pool():
    """Create a mock database pool."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=None)
    pool.fetch = AsyncMock(return_value=[])
    # Mock acquire() for legacy EMA lookups
    mock_conn = AsyncMock()
    mock_conn.fetchrow = AsyncMock(return_value=None)
    pool.acquire = MagicMock(
        return_value=AsyncMock(__aenter__=AsyncMock(return_value=mock_conn), __aexit__=AsyncMock())
    )
    return pool


@pytest.fixture
def base_config():
    """Base trading configuration."""
    return {
        "timezone": "America/Los_Angeles",
        "market_open": "06:30",
        "market_close": "13:00",
        "profit_target_pct": 50,
        "stop_loss_pct": 30,
        "breakeven": {"enabled": True, "trigger_pct": 35, "lock_pct": 5},
        "exit_on_loss_of_ema": {"ema": 8, "reclaim_minutes": 10},
        # Mock time to 10:00 AM to avoid settlement triggering during tests
        "mock_rth_start_time": "1000",
    }


@pytest.fixture
def mock_option_quote():
    """Create a mock option quote."""
    quote = MagicMock()
    quote.price = Decimal("5.50")
    quote.strike = Decimal("6000")
    quote.delta = Decimal("0.50")
    quote.extrinsic = Decimal("2.50")
    quote.iv = 0.25
    quote.gamma = 0.02
    return quote


@pytest.fixture
def monitoring_service(mock_db_pool, base_config):
    """Create a TradeMonitoringService instance with mocked pricing."""
    service = TradeMonitoringService(mock_db_pool, base_config, schwab_clients={})
    # Mock the pricing service
    service.pricing_service = MagicMock()
    service.pricing_service.get_option_quote = AsyncMock()
    return service


def make_trade(
    trade_id="test-trade-123",
    ticker="SPX",
    entry_price=6000.0,
    strike=6000,
    entry_option_price=5.0,
    direction="long",
    option_type="call",
    exit_settings=None,
    breakeven_triggered=False,
    instrument_type="option",
):
    """Create a mock trade dict."""
    trade = {
        "id": trade_id,
        "ticker": ticker,
        "entry_price": Decimal(str(entry_price)),
        "strike": Decimal(str(strike)),
        "entry_option_price": Decimal(str(entry_option_price)),
        "direction": direction,
        "option_type": option_type,
        "profit_target_pct": Decimal("50"),
        "stop_loss_pct": Decimal("30"),
        "breakeven_triggered": breakeven_triggered,
        "peak_pnl_pct": None,
        "max_drawdown_pct": None,
        "instrument_type": instrument_type,
        "trading_account": "Brokerage",
        "target_mode": "option_pct",
        "breakeven_mode": "option_pct",
        "option_symbol": "SPXW_010126C6000",
        "exit_settings": exit_settings,
    }
    return trade


# =============================================================================
# Tests for Exit Settings Integration
# =============================================================================


class TestExitSettingsInMonitoring:
    """Test that exit_settings are properly used in trade monitoring."""

    @pytest.mark.asyncio
    async def test_take_profit_with_exit_settings(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """Trade exits via condition-based take profit."""
        exit_settings = {
            "take_profit": {
                "watch_ticker": "SPX",
                "static_price": 6020.0,
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
            "stop_loss": {
                "watch_ticker": "SPX",
                "static_price": 5980.0,
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
        }

        trade = make_trade(entry_price=6000.0, exit_settings=exit_settings)
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        # Price at take profit level
        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6020.0,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "take_profit"

    @pytest.mark.asyncio
    async def test_stop_loss_with_exit_settings(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """Trade exits via condition-based stop loss."""
        exit_settings = {
            "take_profit": {
                "watch_ticker": "SPX",
                "static_price": 6050.0,
            },
            "stop_loss": {
                "watch_ticker": "SPX",
                "static_price": 5980.0,
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
        }

        trade = make_trade(entry_price=6000.0, exit_settings=exit_settings)
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        # Price at stop loss level
        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=5980.0,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"

    @pytest.mark.asyncio
    async def test_breakeven_trigger_with_exit_settings(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """Breakeven is triggered via exit_settings."""
        exit_settings = {
            "breakeven_trigger": {
                "watch_ticker": "SPX",
                "static_price": 6015.0,
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
        }

        trade = make_trade(
            entry_price=6000.0,
            exit_settings=exit_settings,
            breakeven_triggered=False,
        )
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        # Price at breakeven trigger level
        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6015.0,
        )

        # Breakeven should be triggered (not an exit, but a state change)
        assert len(result.breakeven_triggers) == 1
        assert result.breakeven_triggers[0] == trade["id"]

    @pytest.mark.asyncio
    async def test_breakeven_not_retriggered(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """Breakeven doesn't retrigger if already triggered."""
        exit_settings = {
            "breakeven_trigger": {
                "watch_ticker": "SPX",
                "static_price": 6015.0,
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
        }

        trade = make_trade(
            entry_price=6000.0,
            exit_settings=exit_settings,
            breakeven_triggered=True,  # Already triggered
        )
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6015.0,
        )

        # Should NOT re-trigger breakeven
        assert len(result.breakeven_triggers) == 0

    @pytest.mark.asyncio
    async def test_no_exit_when_conditions_not_met(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """No exit when price is between TP and SL."""
        exit_settings = {
            "take_profit": {
                "watch_ticker": "SPX",
                "static_price": 6050.0,
            },
            "stop_loss": {
                "watch_ticker": "SPX",
                "static_price": 5950.0,
            },
        }

        trade = make_trade(entry_price=6000.0, exit_settings=exit_settings)
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        # Price in the middle
        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6010.0,
        )

        assert len(result.exits) == 0


class TestLegacyFallback:
    """Test that legacy percentage-based exits still work."""

    @pytest.mark.asyncio
    async def test_legacy_stop_loss_without_exit_settings(self, monitoring_service, mock_db_pool):
        """Trade without exit_settings uses legacy percentage stops."""
        trade = make_trade(
            entry_price=6000.0,
            entry_option_price=5.0,
            exit_settings=None,  # No exit_settings
        )
        mock_db_pool.fetch.return_value = [trade]

        # Mock option quote showing 35% loss (beyond 30% stop)
        mock_quote = MagicMock()
        mock_quote.price = Decimal("3.25")  # 35% loss
        mock_quote.strike = Decimal("6000")
        mock_quote.delta = Decimal("0.45")
        mock_quote.extrinsic = Decimal("0.25")
        monitoring_service.pricing_service.get_option_quote.return_value = mock_quote

        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=5980.0,
        )

        # Should trigger legacy stop loss
        assert len(result.exits) == 1
        assert "stop" in result.exits[0].reason.lower()


class TestExitSettingsWithZones:
    """Test zone-based matching scenarios."""

    @pytest.mark.asyncio
    async def test_price_at_zone_edge_triggers(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """Price exactly at zone edge should trigger."""
        exit_settings = {
            "take_profit": {
                "watch_ticker": "SPX",
                "static_price": 6020.0,
                "zone_above": 5.0,
                "zone_below": 5.0,
            },
        }

        trade = make_trade(entry_price=6000.0, exit_settings=exit_settings)
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        # Price at lower zone edge (6015)
        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6015.0,  # zone_low = 6020 - 5 = 6015
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "take_profit"

    @pytest.mark.asyncio
    async def test_price_just_outside_zone_no_trigger(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """Price just outside zone should not trigger."""
        exit_settings = {
            "take_profit": {
                "watch_ticker": "SPX",
                "static_price": 6020.0,
                "zone_above": 5.0,
                "zone_below": 5.0,
            },
        }

        trade = make_trade(entry_price=6000.0, exit_settings=exit_settings)
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        # Price just below zone (6014)
        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6014.0,  # Just outside zone
        )

        assert len(result.exits) == 0


class TestMultipleTradesWithDifferentExitSettings:
    """Test monitoring multiple trades with different exit configs."""

    @pytest.mark.asyncio
    async def test_mixed_exit_settings(self, monitoring_service, mock_db_pool, mock_option_quote):
        """Some trades have exit_settings, others use legacy."""
        trade_with_settings = make_trade(
            trade_id="trade-1",
            entry_price=6000.0,
            exit_settings={
                "take_profit": {
                    "watch_ticker": "SPX",
                    "static_price": 6010.0,
                },
            },
        )

        trade_without_settings = make_trade(
            trade_id="trade-2",
            entry_price=6000.0,
            exit_settings=None,
        )

        mock_db_pool.fetch.return_value = [trade_with_settings, trade_without_settings]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6010.0,
        )

        # Trade 1 should exit via condition-based TP
        exits_trade_1 = [e for e in result.exits if e.trade_id == "trade-1"]
        assert len(exits_trade_1) == 1
        assert exits_trade_1[0].reason == "take_profit"


class TestDynamicLevelExits:
    """Test exits based on dynamic levels (VWAP, EMA, etc.)."""

    @pytest.mark.asyncio
    async def test_exit_at_vwap(self, monitoring_service, mock_db_pool, mock_option_quote):
        """Exit when price reaches dynamic VWAP level."""

        async def mock_fetchrow(query, *args):
            if "levels" in query:
                return {"price": 6025.0}  # VWAP at 6025
            return None

        mock_db_pool.fetchrow = mock_fetchrow

        exit_settings = {
            "take_profit": {
                "watch_ticker": "SPX",
                "level_name": "2d_vwap",
                "zone_above": 3.0,
                "zone_below": 3.0,
            },
        }

        trade = make_trade(entry_price=6000.0, exit_settings=exit_settings)
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        # Price at VWAP
        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6025.0,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "take_profit"

    @pytest.mark.asyncio
    async def test_no_exit_when_level_not_found(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """No exit when dynamic level doesn't exist."""
        mock_db_pool.fetchrow.return_value = None  # Level not found

        exit_settings = {
            "take_profit": {
                "watch_ticker": "SPX",
                "level_name": "nonexistent_level",
            },
        }

        trade = make_trade(entry_price=6000.0, exit_settings=exit_settings)
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6025.0,
        )

        # Should not exit since level doesn't exist
        assert len(result.exits) == 0


class TestMarketConditionExits:
    """Test exits based on market conditions."""

    @pytest.mark.asyncio
    async def test_exit_on_momentum_change(
        self, monitoring_service, mock_db_pool, mock_option_quote
    ):
        """Exit when momentum state changes to bearish."""

        async def mock_fetchrow(query, *args):
            if "market_conditions" in query:
                return {"momentum_state": "bearish"}
            return None

        mock_db_pool.fetchrow = mock_fetchrow

        exit_settings = {
            "stop_loss": {
                "watch_ticker": "SPX",
                "condition_name": "momentum_state",
                "condition_value": "bearish",
            },
        }

        trade = make_trade(entry_price=6000.0, exit_settings=exit_settings)
        mock_db_pool.fetch.return_value = [trade]
        monitoring_service.pricing_service.get_option_quote.return_value = mock_option_quote

        result = await monitoring_service.check_open_trades(
            ticker="SPX",
            current_price=6010.0,  # Price doesn't matter for condition
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"


class TestFuturesWithExitSettings:
    """Test exit_settings with futures (no option pricing needed)."""

    @pytest.mark.asyncio
    async def test_futures_take_profit(self, monitoring_service, mock_db_pool):
        """Futures trade exits via condition-based take profit."""
        exit_settings = {
            "take_profit": {
                "watch_ticker": "MES1",
                "static_price": 6020.0,
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
        }

        trade = make_trade(
            ticker="MES1",
            entry_price=6000.0,
            exit_settings=exit_settings,
            instrument_type="future",
        )
        mock_db_pool.fetch.return_value = [trade]

        # Price at take profit level
        result = await monitoring_service.check_open_trades(
            ticker="MES1",
            current_price=6020.0,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "take_profit"

    @pytest.mark.asyncio
    async def test_futures_stop_loss(self, monitoring_service, mock_db_pool):
        """Futures trade exits via condition-based stop loss."""
        exit_settings = {
            "stop_loss": {
                "watch_ticker": "MES1",
                "static_price": 5980.0,
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
        }

        trade = make_trade(
            ticker="MES1",
            entry_price=6000.0,
            exit_settings=exit_settings,
            instrument_type="future",
        )
        mock_db_pool.fetch.return_value = [trade]

        # Price at stop loss level
        result = await monitoring_service.check_open_trades(
            ticker="MES1",
            current_price=5980.0,
        )

        assert len(result.exits) == 1
        assert result.exits[0].reason == "stop_loss"
