"""
Unit tests for exit_condition_checker.py

Tests condition-based exit evaluation for trades.

Note: These tests require pydantic to be installed. They will be skipped
if pydantic is not available (e.g., when running from outside docker).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock

# Skip all tests in this module if pydantic isn't available
pydantic = pytest.importorskip(
    "pydantic", reason="pydantic required for exit_condition_checker tests"
)

from services.trading._exit_rules import (
    is_condition_met,
    check_condition_based_exits,
    resolve_entry_relative_conditions,
)
from schemas.trading_profiles import ExitCondition, ExitSettings


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_repos():
    """Create a mock Repositories container.

    Mocks all the repository methods used by exit_condition_checker:
    - repos.levels.get_level_price()
    - repos.zones.get_closest_zone()
    - repos.conditions.get_condition()
    """
    repos = MagicMock()

    # Mock levels repository
    repos.levels = MagicMock()
    repos.levels.get_level_price = AsyncMock(return_value=None)

    # Mock zones repository
    repos.zones = MagicMock()
    repos.zones.get_closest_zone = AsyncMock(return_value=None)

    # Mock conditions repository
    repos.conditions = MagicMock()
    repos.conditions.get_condition = AsyncMock(return_value=None)

    return repos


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
    async def test_price_within_zone_triggers(self, mock_repos):
        """Price within zone should trigger condition."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6010.0,
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6008.0}  # Within zone (6005-6015)

        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_price_exactly_at_level_triggers(self, mock_repos):
        """Price exactly at level should trigger."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=0.0,
            zone_below=0.0,
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_price_above_zone_does_not_trigger(self, mock_repos):
        """Price above zone should not trigger."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6010.0}  # Above zone (5995-6005)

        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is False

    @pytest.mark.asyncio
    async def test_price_below_zone_does_not_trigger(self, mock_repos):
        """Price below zone should not trigger."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 5985.0}  # Below zone (5995-6005)

        result = await is_condition_met(condition, prices, entry_price=5980.0, repos=mock_repos)
        assert result is False

    @pytest.mark.asyncio
    async def test_asymmetric_zone(self, mock_repos):
        """Test asymmetric zone_above/zone_below."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=10.0,  # 6010 top
            zone_below=2.0,  # 5998 bottom
        )
        prices = {"SPX": 6008.0}  # Within asymmetric zone

        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is True

        prices = {"SPX": 5997.0}  # Below zone
        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is False


# =============================================================================
# Tests for is_condition_met - Points From Entry
# =============================================================================


class TestPointsFromEntryCondition:
    """Test points-from-entry based exit conditions."""

    @pytest.mark.asyncio
    async def test_positive_points_from_entry(self, mock_repos):
        """Positive points from entry (take profit style)."""
        condition = ExitCondition(
            watch_ticker="SPX",
            points_from_entry=10.0,  # Target at entry + 10
            zone_above=2.0,
            zone_below=2.0,
        )
        prices = {"SPX": 6009.0}  # Entry 6000, target 6010, within zone

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_negative_points_from_entry(self, mock_repos):
        """Negative points from entry (stop loss style)."""
        condition = ExitCondition(
            watch_ticker="SPX",
            points_from_entry=-10.0,  # Stop at entry - 10
            zone_above=2.0,
            zone_below=2.0,
        )
        prices = {"SPX": 5991.0}  # Entry 6000, stop at 5990, within zone

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_points_from_entry_not_reached(self, mock_repos):
        """Price hasn't reached points from entry target."""
        condition = ExitCondition(
            watch_ticker="SPX",
            points_from_entry=10.0,
            zone_above=2.0,
            zone_below=2.0,
        )
        prices = {"SPX": 6005.0}  # Entry 6000, target 6010, not reached

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is False


# =============================================================================
# Tests for is_condition_met - Level Name Lookup
# =============================================================================


class TestLevelNameCondition:
    """Test dynamic level lookup conditions."""

    @pytest.mark.asyncio
    async def test_level_lookup_triggers(self, mock_repos):
        """Level lookup should trigger when price reaches level."""
        mock_repos.levels.get_level_price.return_value = 6020.0

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="prior_rth_high",
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6018.0}  # Within zone of 6020

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_level_with_offset(self, mock_repos):
        """Level with offset should apply offset before zone check."""
        mock_repos.levels.get_level_price.return_value = 6020.0

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="prior_rth_high",
            level_offset=-5.0,  # 5 points below the level
            zone_above=2.0,
            zone_below=2.0,
        )
        # Level is 6020, offset -5 = 6015, zone 6013-6017
        prices = {"SPX": 6015.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_level_not_found(self, mock_repos):
        """Missing level should not trigger."""
        mock_repos.levels.get_level_price.return_value = None

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="nonexistent_level",
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is False


# =============================================================================
# Tests for is_condition_met - Market Condition
# =============================================================================


class TestMarketCondition:
    """Test market condition-based exit triggers."""

    @pytest.mark.asyncio
    async def test_condition_matches_triggers(self, mock_repos):
        """Matching market condition should trigger."""
        mock_repos.conditions.get_condition.return_value = "bearish"

        condition = ExitCondition(
            watch_ticker="SPX",
            condition_name="momentum_state",
            condition_value="bearish",
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_condition_does_not_match(self, mock_repos):
        """Non-matching market condition should not trigger."""
        mock_repos.conditions.get_condition.return_value = "bullish"

        condition = ExitCondition(
            watch_ticker="SPX",
            condition_name="momentum_state",
            condition_value="bearish",
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is False

    @pytest.mark.asyncio
    async def test_condition_not_found(self, mock_repos):
        """Missing market condition should not trigger."""
        mock_repos.conditions.get_condition.return_value = None

        condition = ExitCondition(
            watch_ticker="SPX",
            condition_name="momentum_state",
            condition_value="bearish",
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is False


# =============================================================================
# Tests for is_condition_met - Trigger Timing
# =============================================================================


class TestTriggerTiming:
    """Test trigger_on timing behavior."""

    @pytest.mark.asyncio
    async def test_close_trigger_skipped_without_close_flag(self, mock_repos):
        """Close trigger should not fire without is_candle_close."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=5.0,
            zone_below=5.0,
            trigger_on="close",  # Requires candle close
        )
        prices = {"SPX": 6000.0}  # Price at target

        result = await is_condition_met(
            condition, prices, entry_price=5990.0, repos=mock_repos, is_candle_close=False
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_close_trigger_fires_with_close_flag(self, mock_repos):
        """Close trigger should fire with is_candle_close=True."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=5.0,
            zone_below=5.0,
            trigger_on="close",
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(
            condition, prices, entry_price=5990.0, repos=mock_repos, is_candle_close=True
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_tick_trigger_fires_without_close_flag(self, mock_repos):
        """Default tick trigger should fire on any price update."""
        condition = ExitCondition(
            watch_ticker="SPX",
            static_price=6000.0,
            zone_above=5.0,
            zone_below=5.0,
            trigger_on="tick",  # Default
        )
        prices = {"SPX": 6000.0}

        result = await is_condition_met(
            condition, prices, entry_price=5990.0, repos=mock_repos, is_candle_close=False
        )
        assert result is True


# =============================================================================
# Tests for is_condition_met - Missing Price
# =============================================================================


class TestMissingPrice:
    """Test behavior when price is missing for watch ticker."""

    @pytest.mark.asyncio
    async def test_missing_watch_ticker_price(self, mock_repos):
        """Missing price for watch ticker should not trigger."""
        condition = ExitCondition(
            watch_ticker="MNQ1",  # Not in prices dict
            static_price=21000.0,
            zone_above=5.0,
            zone_below=5.0,
        )
        prices = {"SPX": 6000.0}  # No MNQ1

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is False


# =============================================================================
# Tests for check_condition_based_exits
# =============================================================================


class TestCheckExitConditions:
    """Test the full exit condition evaluation."""

    @pytest.mark.asyncio
    async def test_take_profit_triggered(self, mock_repos):
        """Take profit condition should trigger and return correct reason."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6020.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                static_price=5980.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
        )
        prices = {"SPX": 6018.0}  # At take profit level

        result = await check_condition_based_exits(
            exit_settings=exit_settings,
            current_prices=prices,
            entry_price=6000.0,
            repos=mock_repos,
        )

        assert result.triggered is True
        assert result.reason == "take_profit"
        assert "6020.0" in result.details

    @pytest.mark.asyncio
    async def test_stop_loss_triggered(self, mock_repos):
        """Stop loss condition should trigger when take profit not hit."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6020.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                static_price=5980.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
        )
        prices = {"SPX": 5982.0}  # At stop loss level

        result = await check_condition_based_exits(
            exit_settings=exit_settings,
            current_prices=prices,
            entry_price=6000.0,
            repos=mock_repos,
        )

        assert result.triggered is True
        assert result.reason == "stop_loss"

    @pytest.mark.asyncio
    async def test_take_profit_priority_over_stop(self, mock_repos):
        """When both conditions met, take profit should have priority."""
        # Overlapping zones where both could trigger
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6000.0,
                zone_above=10.0,
                zone_below=10.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                static_price=6000.0,
                zone_above=10.0,
                zone_below=10.0,
            ),
        )
        prices = {"SPX": 6000.0}

        result = await check_condition_based_exits(
            exit_settings=exit_settings,
            current_prices=prices,
            entry_price=5950.0,
            repos=mock_repos,
        )

        assert result.triggered is True
        assert result.reason == "take_profit"  # TP wins

    @pytest.mark.asyncio
    async def test_no_conditions_triggered(self, mock_repos):
        """No trigger when price doesn't meet any condition."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6050.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                static_price=5950.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
        )
        prices = {"SPX": 6000.0}  # Between TP and SL

        result = await check_condition_based_exits(
            exit_settings=exit_settings,
            current_prices=prices,
            entry_price=6000.0,
            repos=mock_repos,
        )

        assert result.triggered is False
        assert result.reason is None

    @pytest.mark.asyncio
    async def test_breakeven_trigger(self, mock_repos):
        """Breakeven trigger should fire when not already triggered."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6050.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
            breakeven_trigger=ExitCondition(
                watch_ticker="SPX",
                static_price=6020.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
        )
        prices = {"SPX": 6018.0}  # At breakeven trigger

        result = await check_condition_based_exits(
            exit_settings=exit_settings,
            current_prices=prices,
            entry_price=6000.0,
            repos=mock_repos,
            breakeven_triggered=False,
        )

        assert result.triggered is True
        assert result.reason == "breakeven_trigger"

    @pytest.mark.asyncio
    async def test_breakeven_skipped_when_already_triggered(self, mock_repos):
        """Breakeven should not re-trigger if already triggered."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6050.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
            breakeven_trigger=ExitCondition(
                watch_ticker="SPX",
                static_price=6020.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
        )
        prices = {"SPX": 6018.0}

        result = await check_condition_based_exits(
            exit_settings=exit_settings,
            current_prices=prices,
            entry_price=6000.0,
            repos=mock_repos,
            breakeven_triggered=True,  # Already triggered
        )

        assert result.triggered is False

    @pytest.mark.asyncio
    async def test_empty_exit_settings(self, mock_repos):
        """Empty exit settings should not trigger."""
        exit_settings = ExitSettings()  # No conditions
        prices = {"SPX": 6000.0}

        result = await check_condition_based_exits(
            exit_settings=exit_settings,
            current_prices=prices,
            entry_price=6000.0,
            repos=mock_repos,
        )

        assert result.triggered is False


# =============================================================================
# Tests for resolve_entry_relative_conditions
# =============================================================================


class TestResolveEntryRelativeConditions:
    """Test resolution of entry-relative conditions to static prices."""

    def test_resolves_take_profit(self):
        """Take profit points_from_entry should convert to static_price."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=20.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings=exit_settings,
            entry_price=6000.0,
            trade_ticker="SPX",
        )

        assert resolved.take_profit.static_price == 6020.0
        assert resolved.take_profit.points_from_entry is None

    def test_resolves_stop_loss(self):
        """Stop loss points_from_entry should convert to static_price."""
        exit_settings = ExitSettings(
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=-15.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings=exit_settings,
            entry_price=6000.0,
            trade_ticker="SPX",
        )

        assert resolved.stop_loss.static_price == 5985.0
        assert resolved.stop_loss.points_from_entry is None

    def test_resolves_breakeven_trigger(self):
        """Breakeven trigger points_from_entry should convert to static_price."""
        exit_settings = ExitSettings(
            breakeven_trigger=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=10.0,
                zone_above=2.0,
                zone_below=2.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings=exit_settings,
            entry_price=6000.0,
            trade_ticker="SPX",
        )

        assert resolved.breakeven_trigger.static_price == 6010.0
        assert resolved.breakeven_trigger.points_from_entry is None

    def test_leaves_non_relative_unchanged(self):
        """Static price conditions should not be modified."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                static_price=6030.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings=exit_settings,
            entry_price=6000.0,
            trade_ticker="SPX",
        )

        assert resolved.take_profit.static_price == 6030.0
        assert resolved.take_profit.points_from_entry is None

    def test_resolves_multiple_conditions(self):
        """All entry-relative conditions should be resolved."""
        exit_settings = ExitSettings(
            take_profit=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=25.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
            stop_loss=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=-10.0,
                zone_above=5.0,
                zone_below=5.0,
            ),
            breakeven_trigger=ExitCondition(
                watch_ticker="SPX",
                points_from_entry=15.0,
                zone_above=2.0,
                zone_below=2.0,
            ),
        )

        resolved = resolve_entry_relative_conditions(
            exit_settings=exit_settings,
            entry_price=6000.0,
            trade_ticker="SPX",
        )

        assert resolved.take_profit.static_price == 6025.0
        assert resolved.stop_loss.static_price == 5990.0
        assert resolved.breakeven_trigger.static_price == 6015.0


# =============================================================================
# Tests for Zone-based Conditions
# =============================================================================


class TestZoneBasedCondition:
    """Test demand/supply zone-based exit conditions."""

    @pytest.mark.asyncio
    async def test_demand_zone_entry(self, mock_repos):
        """Demand zone entry should trigger when price enters zone."""
        # Zone from 5990 to 6000
        mock_repos.zones.get_closest_zone.return_value = (6000.0, 5990.0)

        condition = ExitCondition(
            watch_ticker="SPX",
            zone_type="demand",
            zone_entry_points=3.0,  # Trigger when 3 pts into zone from top
        )
        prices = {"SPX": 5997.0}  # 3 pts below top (6000), within zone

        result = await is_condition_met(condition, prices, entry_price=6010.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_demand_zone_not_deep_enough(self, mock_repos):
        """Demand zone should not trigger if not deep enough."""
        mock_repos.zones.get_closest_zone.return_value = (6000.0, 5990.0)

        condition = ExitCondition(
            watch_ticker="SPX",
            zone_type="demand",
            zone_entry_points=5.0,  # Need 5 pts into zone
        )
        prices = {"SPX": 5998.0}  # Only 2 pts into zone

        result = await is_condition_met(condition, prices, entry_price=6010.0, repos=mock_repos)
        assert result is False

    @pytest.mark.asyncio
    async def test_supply_zone_entry(self, mock_repos):
        """Supply zone entry should trigger when price enters zone."""
        # Zone from 6010 to 6020
        mock_repos.zones.get_closest_zone.return_value = (6020.0, 6010.0)

        condition = ExitCondition(
            watch_ticker="SPX",
            zone_type="supply",
            zone_entry_points=3.0,  # Trigger when 3 pts into zone from bottom
        )
        prices = {"SPX": 6013.0}  # 3 pts above bottom (6010), within zone

        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_supply_zone_not_deep_enough(self, mock_repos):
        """Supply zone should not trigger if not deep enough."""
        mock_repos.zones.get_closest_zone.return_value = (6020.0, 6010.0)

        condition = ExitCondition(
            watch_ticker="SPX",
            zone_type="supply",
            zone_entry_points=5.0,  # Need 5 pts into zone
        )
        prices = {"SPX": 6012.0}  # Only 2 pts into zone

        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is False

    @pytest.mark.asyncio
    async def test_zone_not_found(self, mock_repos):
        """Missing zone should not trigger."""
        mock_repos.zones.get_closest_zone.return_value = None

        condition = ExitCondition(
            watch_ticker="SPX",
            zone_type="demand",
            zone_entry_points=3.0,
        )
        prices = {"SPX": 5995.0}

        result = await is_condition_met(condition, prices, entry_price=6000.0, repos=mock_repos)
        assert result is False

    @pytest.mark.asyncio
    async def test_price_below_demand_zone(self, mock_repos):
        """Price below demand zone bottom should not trigger."""
        mock_repos.zones.get_closest_zone.return_value = (6000.0, 5990.0)

        condition = ExitCondition(
            watch_ticker="SPX",
            zone_type="demand",
            zone_entry_points=3.0,
        )
        prices = {"SPX": 5985.0}  # Below zone bottom

        result = await is_condition_met(condition, prices, entry_price=6010.0, repos=mock_repos)
        assert result is False

    @pytest.mark.asyncio
    async def test_price_above_supply_zone(self, mock_repos):
        """Price above supply zone top should not trigger."""
        mock_repos.zones.get_closest_zone.return_value = (6020.0, 6010.0)

        condition = ExitCondition(
            watch_ticker="SPX",
            zone_type="supply",
            zone_entry_points=3.0,
        )
        prices = {"SPX": 6025.0}  # Above zone top

        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is False


# =============================================================================
# Tests for Level with Offset
# =============================================================================


class TestLevelWithOffset:
    """Test level lookups with offset values."""

    @pytest.mark.asyncio
    async def test_positive_offset(self, mock_repos):
        """Positive offset adds to level price."""
        mock_repos.levels.get_level_price.return_value = 6000.0

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="vwap",
            level_offset=10.0,  # 10 pts above VWAP
            zone_above=2.0,
            zone_below=2.0,
        )
        # Level 6000 + offset 10 = 6010, zone 6008-6012
        prices = {"SPX": 6010.0}

        result = await is_condition_met(condition, prices, entry_price=5990.0, repos=mock_repos)
        assert result is True

    @pytest.mark.asyncio
    async def test_negative_offset(self, mock_repos):
        """Negative offset subtracts from level price."""
        mock_repos.levels.get_level_price.return_value = 6000.0

        condition = ExitCondition(
            watch_ticker="SPX",
            level_name="vwap",
            level_offset=-5.0,  # 5 pts below VWAP
            zone_above=2.0,
            zone_below=2.0,
        )
        # Level 6000 - offset 5 = 5995, zone 5993-5997
        prices = {"SPX": 5995.0}

        result = await is_condition_met(condition, prices, entry_price=6010.0, repos=mock_repos)
        assert result is True
