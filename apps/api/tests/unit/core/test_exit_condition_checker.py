"""
Unit tests for exit_condition_checker.py

Tests condition-based exit evaluation for trades.

Note: These tests require pydantic to be installed. They will be skipped
if pydantic is not available (e.g., when running from outside docker).
"""

import pytest
from unittest.mock import AsyncMock

# Skip all tests in this module if pydantic isn't available
pydantic = pytest.importorskip(
    "pydantic", reason="pydantic required for exit_condition_checker tests"
)

from core.exit_condition_checker import (
    is_condition_met,
    check_exit_conditions,
    resolve_entry_relative_conditions,
)
from schemas.trading_profiles import ExitCondition, ExitSettings


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_db_pool():
    """Create a mock database pool."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=None)
    return pool


@pytest.fixture
def basic_prices():
    """Basic price dict for testing."""
    return {"SPX": 6000.0, "MES1": 6005.0, "MNQ1": 21000.0}


# =============================================================================
# Tests for is_condition_met - Static Price
# =============================================================================


class TestStaticPriceCondition:
    """Test static price-based exit conditions."""

    @pytest.mark.asyncio
    async def test_price_within_zone_triggers(self, mock_db_pool):
        """Price within zone should trigger condition."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6010.0,
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6008.0}  # Within zone (6005-6015)

        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_price_exactly_at_level_triggers(self, mock_db_pool):
        """Price exactly at level should trigger."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=0.0,
            zone_below=0.0,
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_price_above_zone_does_not_trigger(self, mock_db_pool):
        """Price above zone should not trigger."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6010.0}  # Above zone (5995-6005)

        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_price_below_zone_does_not_trigger(self, mock_db_pool):
        """Price below zone should not trigger."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 5990.0}  # Below zone (5995-6005)

        result = await is_condition_met(condition, prices, entry_price=5980.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_asymmetric_zone(self, mock_db_pool):
        """Test with asymmetric zone (different above/below)."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=10.0,  # Zone extends to 6010
            zone_below=2.0,  # Zone extends to 5998
        )

        # Price at 6008 should trigger (within 6010 ceiling)
        prices = {"SPX": 6008.0}
        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is True

        # Price at 5996 should NOT trigger (below 5998 floor)
        prices = {"SPX": 5996.0}
        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is False


# =============================================================================
# Tests for is_condition_met - Points From Entry
# =============================================================================


class TestPointsFromEntryCondition:
    """Test entry-relative exit conditions."""

    @pytest.mark.asyncio
    async def test_positive_offset_profit_target(self, mock_db_pool):
        """Positive offset for take profit."""
        condition = ExitCondition(
            watch_ticker="SPX",
            points_from_entry=10.0,  # TP at entry + 10
            zone_above=2.0,
            zone_below=2.0,
        )
        entry_price = 6000.0
        # Level is 6010, zone is 6008-6012
        prices = {"SPX": 6010.0}

        result = await is_condition_met(
            condition, prices, entry_price=entry_price, db_pool=mock_db_pool
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_negative_offset_stop_loss(self, mock_db_pool):
        """Negative offset for stop loss."""
        condition = ExitCondition(
            watch_ticker="SPX",
            points_from_entry=-15.0,  # SL at entry - 15
            zone_above=2.0,
            zone_below=2.0,
        )
        entry_price = 6000.0
        # Level is 5985, zone is 5983-5987
        prices = {"SPX": 5985.0}

        result = await is_condition_met(
            condition, prices, entry_price=entry_price, db_pool=mock_db_pool
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_not_yet_at_target(self, mock_db_pool):
        """Price hasn't reached target yet."""
        condition = ExitCondition(
            watch_ticker="SPX",
            points_from_entry=20.0,
            zone_above=2.0,
            zone_below=2.0,
        )
        entry_price = 6000.0
        # Target is 6020, but price is only 6010
        prices = {"SPX": 6010.0}

        result = await is_condition_met(
            condition, prices, entry_price=entry_price, db_pool=mock_db_pool
        )
        assert result is False


# =============================================================================
# Tests for is_condition_met - Level Name Lookup
# =============================================================================


class TestLevelNameCondition:
    """Test dynamic level-based exit conditions."""

    @pytest.mark.asyncio
    async def test_level_found_and_price_in_zone(self, mock_db_pool):
        """Level exists and price is in zone."""
        mock_db_pool.fetchrow.return_value = {"price": 6050.0}

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="2d_vwap",
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6048.0}  # Within 6045-6055

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_level_not_found(self, mock_db_pool):
        """Level doesn't exist - should not trigger."""
        mock_db_pool.fetchrow.return_value = None

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="nonexistent_level",
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6050.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_cross_ticker_level_lookup(self, mock_db_pool):
        """Watch different ticker than trade ticker."""
        mock_db_pool.fetchrow.return_value = {"price": 21500.0}

        condition = ExitCondition(
            watch_ticker="MNQ1",  # Watch NQ
            level_name="2d_vwap",
            zone_above=50.0,
            zone_below=50.0,
        )
        # Trade might be on MES1 but we're watching MNQ1
        prices = {"MES1": 6000.0, "MNQ1": 21480.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is True


# =============================================================================
# Tests for is_condition_met - Market Condition
# =============================================================================


class TestMarketConditionTrigger:
    """Test market condition-based exit conditions."""

    @pytest.mark.asyncio
    async def test_condition_matches(self, mock_db_pool):
        """Market condition matches expected value."""
        mock_db_pool.fetchrow.return_value = {"momentum_state": "bearish"}

        condition = ExitCondition(
            watch_ticker="SPX",
            condition_name="momentum_state",
            condition_value="bearish",
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_condition_does_not_match(self, mock_db_pool):
        """Market condition doesn't match expected value."""
        mock_db_pool.fetchrow.return_value = {"momentum_state": "bullish"}

        condition = ExitCondition(
            watch_ticker="SPX",
            condition_name="momentum_state",
            condition_value="bearish",  # Looking for bearish
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_condition_not_found(self, mock_db_pool):
        """Market condition record doesn't exist."""
        mock_db_pool.fetchrow.return_value = None

        condition = ExitCondition(
            watch_ticker="SPX",
            condition_name="momentum_state",
            condition_value="bearish",
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is False


# =============================================================================
# Tests for is_condition_met - Trigger Timing
# =============================================================================


class TestTriggerTiming:
    """Test trigger_on timing (tick vs close)."""

    @pytest.mark.asyncio
    async def test_tick_trigger_fires_on_any_update(self, mock_db_pool):
        """trigger_on='tick' fires on any price update."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            trigger_on="tick",
        )
        prices = {"SPX": 6000.0}

        # Should trigger even without is_candle_close
        result = await is_condition_met(
            condition,
            prices,
            entry_price=5990.0,
            db_pool=mock_db_pool,
            is_candle_close=False,
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_close_trigger_requires_candle_close(self, mock_db_pool):
        """trigger_on='close' only fires on candle close."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            trigger_on="close",
        )
        prices = {"SPX": 6000.0}

        # Should NOT trigger without candle close
        result = await is_condition_met(
            condition,
            prices,
            entry_price=5990.0,
            db_pool=mock_db_pool,
            is_candle_close=False,
        )
        assert result is False

        # Should trigger WITH candle close
        result = await is_condition_met(
            condition,
            prices,
            entry_price=5990.0,
            db_pool=mock_db_pool,
            is_candle_close=True,
        )
        assert result is True


# =============================================================================
# Tests for is_condition_met - Missing Price
# =============================================================================


class TestMissingPrice:
    """Test behavior when price is not available."""

    @pytest.mark.asyncio
    async def test_missing_ticker_price(self, mock_db_pool):
        """No price for watched ticker should not trigger."""
        condition = ExitCondition(
            watch_ticker="MNQ1",
            static_price=21000.0,
        )
        prices = {"SPX": 6000.0}  # MNQ1 not in prices

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is False


# =============================================================================
# Tests for check_exit_conditions
# =============================================================================


class TestCheckExitConditions:
    """Test the main exit condition checking function."""

    @pytest.mark.asyncio
    async def test_take_profit_triggered(self, mock_db_pool):
        """Take profit condition is met."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6020.0,
                zone_above=2.0,
                zone_below=2.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                static_price=5980.0,
                zone_above=2.0,
                zone_below=2.0,
            ),
        )
        prices = {"SPX": 6020.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
        )

        assert result.triggered is True
        assert result.reason == "take_profit"
        assert "take profit" in result.details.lower()

    @pytest.mark.asyncio
    async def test_stop_loss_triggered(self, mock_db_pool):
        """Stop loss condition is met."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6020.0,
                zone_above=2.0,
                zone_below=2.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                static_price=5980.0,
                zone_above=2.0,
                zone_below=2.0,
            ),
        )
        prices = {"SPX": 5980.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
        )

        assert result.triggered is True
        assert result.reason == "stop_loss"

    @pytest.mark.asyncio
    async def test_take_profit_has_priority_over_stop_loss(self, mock_db_pool):
        """When both TP and SL would trigger, TP wins."""
        # Overlapping zones
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6000.0,
                zone_above=50.0,
                zone_below=50.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                static_price=6000.0,
                zone_above=50.0,
                zone_below=50.0,
            ),
        )
        prices = {"SPX": 6000.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
        )

        assert result.triggered is True
        assert result.reason == "take_profit"  # TP has priority

    @pytest.mark.asyncio
    async def test_breakeven_trigger_fires(self, mock_db_pool):
        """Breakeven trigger fires when not already triggered."""
        exit_settings = ExitSettings(
            breakeven_trigger=ExitCondition(
                watch_ticker="SPX",
                static_price=6010.0,
                zone_above=2.0,
                zone_below=2.0,
            ),
        )
        prices = {"SPX": 6010.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
            breakeven_triggered=False,
        )

        assert result.triggered is True
        assert result.reason == "breakeven_trigger"

    @pytest.mark.asyncio
    async def test_breakeven_skipped_when_already_triggered(self, mock_db_pool):
        """Breakeven doesn't fire if already triggered."""
        exit_settings = ExitSettings(
            breakeven_trigger=ExitCondition(
                watch_ticker="SPX",
                static_price=6010.0,
                zone_above=2.0,
                zone_below=2.0,
            ),
        )
        prices = {"SPX": 6010.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
            breakeven_triggered=True,  # Already triggered
        )

        assert result.triggered is False

    @pytest.mark.asyncio
    async def test_no_conditions_met(self, mock_db_pool):
        """No exit conditions are met."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6050.0,  # Far above current
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                static_price=5950.0,  # Far below current
            ),
        )
        prices = {"SPX": 6000.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
        )

        assert result.triggered is False
        assert result.reason is None

    @pytest.mark.asyncio
    async def test_empty_exit_settings(self, mock_db_pool):
        """No conditions configured at all."""
        exit_settings = ExitSettings()  # All None
        prices = {"SPX": 6000.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
        )

        assert result.triggered is False


# =============================================================================
# Tests for resolve_entry_relative_conditions
# =============================================================================


class TestResolveEntryRelativeConditions:
    """Test resolving points_from_entry to static prices."""

    def test_resolves_take_profit_offset(self):
        """Resolves positive offset for take profit."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=15.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings, entry_price=6000.0, trade_ticker="SPX"
        )

        assert resolved.take_profit.static_price == 6015.0
        assert resolved.take_profit.points_from_entry is None

    def test_resolves_stop_loss_offset(self):
        """Resolves negative offset for stop loss."""
        exit_settings = ExitSettings(
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=-20.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings, entry_price=6000.0, trade_ticker="SPX"
        )

        assert resolved.stop_loss.static_price == 5980.0
        assert resolved.stop_loss.points_from_entry is None

    def test_resolves_breakeven_offset(self):
        """Resolves breakeven trigger offset."""
        exit_settings = ExitSettings(
            breakeven_trigger=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=10.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings, entry_price=6000.0, trade_ticker="SPX"
        )

        assert resolved.breakeven_trigger.static_price == 6010.0
        assert resolved.breakeven_trigger.points_from_entry is None

    def test_leaves_static_price_unchanged(self):
        """Static prices are not modified."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6100.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings, entry_price=6000.0, trade_ticker="SPX"
        )

        assert resolved.take_profit.static_price == 6100.0

    def test_leaves_level_name_unchanged(self):
        """Level names are not modified."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                level_name="2d_vwap",
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings, entry_price=6000.0, trade_ticker="SPX"
        )

        assert resolved.take_profit.level_name == "2d_vwap"
        assert resolved.take_profit.static_price is None

    def test_resolves_multiple_conditions(self):
        """Resolves all conditions at once."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=20.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=-15.0,
            ),
            breakeven_trigger=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=8.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings, entry_price=6000.0, trade_ticker="SPX"
        )

        assert resolved.take_profit.static_price == 6020.0
        assert resolved.stop_loss.static_price == 5985.0
        assert resolved.breakeven_trigger.static_price == 6008.0

    def test_does_not_mutate_original(self):
        """Original exit_settings is not modified."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=15.0,
            ),
        )

        resolve_entry_relative_conditions(exit_settings, entry_price=6000.0, trade_ticker="SPX")

        # Original should still have points_from_entry
        assert exit_settings.take_profit.points_from_entry == 15.0
        assert exit_settings.take_profit.static_price is None


# =============================================================================
# Tests for Cross-Ticker Scenarios
# =============================================================================


class TestCrossTickerExits:
    """Test cross-ticker exit scenarios (e.g., exit MES1 based on MNQ1)."""

    @pytest.mark.asyncio
    async def test_exit_mes_when_mnq_hits_level(self, mock_db_pool):
        """Exit MES1 trade when MNQ1 hits its VWAP."""
        mock_db_pool.fetchrow.return_value = {"price": 21500.0}

        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="MNQ1",  # Watch NQ, not ES
                level_name="2d_vwap",
                zone_above=25.0,
                zone_below=25.0,
            ),
        )
        # MES1 trade, but MNQ1 hit its VWAP
        prices = {"MES1": 6000.0, "MNQ1": 21490.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=5980.0,  # MES1 entry
            db_pool=mock_db_pool,
        )

        assert result.triggered is True
        assert result.reason == "take_profit"

    @pytest.mark.asyncio
    async def test_different_ticker_for_tp_and_sl(self, mock_db_pool):
        """TP watches MNQ1, SL watches MES1."""

        # Configure level lookups
        async def mock_fetchrow(query, ticker, level, *args):
            if ticker == "MNQ1":
                return {"price": 21500.0}
            elif ticker == "MES1":
                return {"price": 5950.0}
            return None

        mock_db_pool.fetchrow = mock_fetchrow

        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="MNQ1",
                level_name="2d_vwap",
                zone_above=25.0,
                zone_below=25.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="MES1",
                level_name="ONL",
                zone_above=5.0,
                zone_below=5.0,
            ),
        )

        # MNQ1 at TP, MES1 not at SL
        prices = {"MES1": 6000.0, "MNQ1": 21490.0}

        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=5980.0,
            db_pool=mock_db_pool,
        )

        assert result.triggered is True
        assert result.reason == "take_profit"


# =============================================================================
# Tests for EMA Exit (trigger_on='close')
# =============================================================================


class TestEMAStyleExits:
    """Test EMA-style exits that require candle close."""

    @pytest.mark.asyncio
    async def test_ema_exit_on_close(self, mock_db_pool):
        """EMA exit triggers on candle close below level."""
        mock_db_pool.fetchrow.return_value = {"price": 6010.0}  # 5m8EMA at 6010

        exit_settings = ExitSettings(
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                level_name="5m8EMA",
                zone_above=0.0,
                zone_below=5.0,  # Must close at or below EMA-5
                trigger_on="close",
            ),
        )
        prices = {"SPX": 6008.0}  # Below EMA

        # Should NOT trigger on tick
        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
            is_candle_close=False,
        )
        assert result.triggered is False

        # SHOULD trigger on close
        result = await check_exit_conditions(
            exit_settings,
            prices,
            entry_price=6000.0,
            db_pool=mock_db_pool,
            is_candle_close=True,
        )
        assert result.triggered is True
        assert result.reason == "stop_loss"


# =============================================================================
# Tests for Edge Cases
# =============================================================================


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    @pytest.mark.asyncio
    async def test_zero_zone(self, mock_db_pool):
        """Zero zone requires exact price match."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=0.0,
            zone_below=0.0,
        )

        # Exact match - triggers
        prices = {"SPX": 6000.0}
        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is True

        # 0.01 off - doesn't trigger
        prices = {"SPX": 6000.01}
        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_very_large_zone(self, mock_db_pool):
        """Very large zone captures wide price range."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=100.0,
            zone_below=100.0,
        )

        # Price within massive zone
        prices = {"SPX": 6090.0}
        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_negative_entry_relative_for_bearish(self, mock_db_pool):
        """Bearish trade: TP below entry, SL above entry."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=-20.0,  # TP below for bearish
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=10.0,  # SL above for bearish
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings, entry_price=6000.0, trade_ticker="SPX"
        )

        # For bearish trade: TP at 5980, SL at 6010
        assert resolved.take_profit.static_price == 5980.0
        assert resolved.stop_loss.static_price == 6010.0

    @pytest.mark.asyncio
    async def test_no_trigger_configured(self, mock_db_pool):
        """Condition with no trigger type configured."""
        condition = ExitCondition(
            watch_ticker="SPX",
            # No static_price, no level_name, no points_from_entry, no condition
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is False


# =============================================================================
# Tests for Level Offset (level_name + level_offset)
# =============================================================================


class TestLevelOffset:
    """Test level-based exits with point offsets (e.g., '5 pts below 8EMA')."""

    @pytest.mark.asyncio
    async def test_level_with_negative_offset(self, mock_db_pool):
        """Exit 5 points below the level."""
        mock_db_pool.fetchrow.return_value = {"price": 6000.0}  # Level at 6000

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="5m8EMA",
            level_offset=-5.0,  # 5 pts below -> target 5995
            zone_above=2.0,
            zone_below=2.0,
        )
        # Price at 5994 - within zone of 5993-5997
        prices = {"SPX": 5994.0}

        result = await is_condition_met(condition, prices, entry_price=6010.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_level_with_positive_offset(self, mock_db_pool):
        """Exit 3 points above the level."""
        mock_db_pool.fetchrow.return_value = {"price": 6000.0}  # Level at 6000

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="prior_rth_low",
            level_offset=3.0,  # 3 pts above -> target 6003
            zone_above=1.0,
            zone_below=1.0,
        )
        # Price at 6003 - within zone of 6002-6004
        prices = {"SPX": 6003.0}

        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_level_offset_not_in_range(self, mock_db_pool):
        """Price not in offset zone doesn't trigger."""
        mock_db_pool.fetchrow.return_value = {"price": 6000.0}  # Level at 6000

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="5m8EMA",
            level_offset=-10.0,  # 10 pts below -> target 5990
            zone_above=2.0,
            zone_below=2.0,
        )
        # Price at 6000 - not near 5990 zone (5988-5992)
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6010.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_level_with_zero_offset(self, mock_db_pool):
        """Zero offset is same as no offset."""
        mock_db_pool.fetchrow.return_value = {"price": 6000.0}

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="prior_rth_high",
            level_offset=0.0,  # No offset
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6003.0}  # Within zone

        result = await is_condition_met(condition, prices, entry_price=5990.0, db_pool=mock_db_pool)
        assert result is True


# =============================================================================
# Tests for Zone-Based Exits (demand/supply zones)
# =============================================================================


class TestZoneBasedExits:
    """Test exits triggered by price entering demand/supply zones."""

    @pytest.mark.asyncio
    async def test_demand_zone_entry(self, mock_db_pool):
        """Exit when price enters demand zone by N points."""
        # Mock zone lookup - demand zone from 5990 to 6000
        mock_db_pool.fetch.return_value = [{"top_price": 6000.0, "bottom_price": 5990.0}]

        condition = ExitCondition(
            watch_ticker="MES1",
            zone_type="demand",
            zone_entry_points=3.0,  # Trigger when 3pts into zone (at or below 5997)
        )
        # Price at 5996 - 4 pts into zone from top (6000), triggers
        prices = {"MES1": 5996.0}

        result = await is_condition_met(condition, prices, entry_price=6010.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_demand_zone_not_deep_enough(self, mock_db_pool):
        """Price in zone but not deep enough doesn't trigger."""
        mock_db_pool.fetch.return_value = [{"top_price": 6000.0, "bottom_price": 5990.0}]

        condition = ExitCondition(
            watch_ticker="MES1",
            zone_type="demand",
            zone_entry_points=5.0,  # Need 5pts into zone (at or below 5995)
        )
        # Price at 5998 - only 2 pts into zone
        prices = {"MES1": 5998.0}

        result = await is_condition_met(condition, prices, entry_price=6010.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_supply_zone_entry(self, mock_db_pool):
        """Exit when price enters supply zone by N points."""
        # Mock zone lookup - supply zone from 6010 to 6020
        mock_db_pool.fetch.return_value = [{"top_price": 6020.0, "bottom_price": 6010.0}]

        condition = ExitCondition(
            watch_ticker="MES1",
            zone_type="supply",
            zone_entry_points=4.0,  # Trigger when 4pts into zone (at or above 6014)
        )
        # Price at 6015 - 5 pts into zone from bottom (6010), triggers
        prices = {"MES1": 6015.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_supply_zone_not_deep_enough(self, mock_db_pool):
        """Price in supply zone but not deep enough doesn't trigger."""
        mock_db_pool.fetch.return_value = [{"top_price": 6020.0, "bottom_price": 6010.0}]

        condition = ExitCondition(
            watch_ticker="MES1",
            zone_type="supply",
            zone_entry_points=5.0,  # Need 5pts into zone (at or above 6015)
        )
        # Price at 6012 - only 2 pts into zone
        prices = {"MES1": 6012.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_no_zone_found(self, mock_db_pool):
        """No matching zone doesn't trigger."""
        mock_db_pool.fetch.return_value = []  # No zones

        condition = ExitCondition(
            watch_ticker="MES1",
            zone_type="demand",
            zone_entry_points=5.0,
        )
        prices = {"MES1": 5995.0}

        result = await is_condition_met(condition, prices, entry_price=6010.0, db_pool=mock_db_pool)
        assert result is False

    @pytest.mark.asyncio
    async def test_closest_zone_selected(self, mock_db_pool):
        """When multiple zones exist, closest to price is used."""
        # Two demand zones
        mock_db_pool.fetch.return_value = [
            {"top_price": 5900.0, "bottom_price": 5890.0},  # Far zone
            {"top_price": 6000.0, "bottom_price": 5990.0},  # Near zone
        ]

        condition = ExitCondition(
            watch_ticker="MES1",
            zone_type="demand",
            zone_entry_points=3.0,
        )
        # Price near the 5990-6000 zone
        prices = {"MES1": 5996.0}

        result = await is_condition_met(condition, prices, entry_price=6010.0, db_pool=mock_db_pool)
        assert result is True

    @pytest.mark.asyncio
    async def test_zone_with_zero_entry_points(self, mock_db_pool):
        """Zero entry points means trigger at zone edge."""
        mock_db_pool.fetch.return_value = [{"top_price": 6000.0, "bottom_price": 5990.0}]

        condition = ExitCondition(
            watch_ticker="MES1",
            zone_type="demand",
            zone_entry_points=0.0,  # Trigger at top of zone
        )
        # Price exactly at zone top
        prices = {"MES1": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6010.0, db_pool=mock_db_pool)
        assert result is True
