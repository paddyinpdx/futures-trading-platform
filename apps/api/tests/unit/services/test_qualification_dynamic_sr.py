"""
Unit tests for dynamic support/resistance classification in qualification.

Tests the changes from Jan 2026 to fix the ticker mismatch issue:
- _find_nearest_level() now uses dynamic classification (not hardcoded lists)
- _find_nearest_zone_support/resistance for FVG zones
- _assess_data_completeness for trace step
- Position ticker validation
"""

from typing import Any

import pytest
import pytz

from services.trading._qualification import TradeAlertQualifier


@pytest.fixture
def qualifier():
    """Create a TradeAlertQualifier instance for testing."""
    config: dict[str, Any] = {
        "level_alignment": {
            "max_distance": 10.0,
            "aligned_bonus": 15,
            "opposing_penalty": -20,
            "max_bonus": 25,
            "max_penalty": -25,
        },
    }
    tz = pytz.timezone("America/Los_Angeles")
    return TradeAlertQualifier(config, tz)


class TestDynamicSupportResistanceClassification:
    """Test that support/resistance is classified dynamically by price position."""

    def test_find_nearest_support_level_below_price(self, qualifier: TradeAlertQualifier):
        """Support levels are those BELOW current price."""
        levels = {
            "settlement": {"price": 6100.0, "ticker": "MES1"},  # Below price - support
            "prior_rth_high": {"price": 6150.0, "ticker": "MES1"},  # Above price - resistance
            "val": {"price": 6090.0, "ticker": "MES1"},  # Below price - support
        }
        current_price = 6120.0

        result = qualifier._find_nearest_level(current_price, levels, "support", "bullish")

        assert result is not None
        assert result["name"] == "settlement"  # Nearest below is at 6100
        assert result["price"] == 6100.0
        assert result["distance"] == 20.0  # 6120 - 6100
        assert result["side"] == "above"  # Price is above the level

    def test_find_nearest_resistance_level_above_price(self, qualifier: TradeAlertQualifier):
        """Resistance levels are those ABOVE current price."""
        levels = {
            "settlement": {"price": 6100.0, "ticker": "MES1"},  # Below price - support
            "prior_rth_high": {"price": 6150.0, "ticker": "MES1"},  # Above price - resistance
            "vah": {"price": 6160.0, "ticker": "MES1"},  # Above price - resistance
        }
        current_price = 6120.0

        result = qualifier._find_nearest_level(current_price, levels, "resistance", "bullish")

        assert result is not None
        assert result["name"] == "prior_rth_high"  # Nearest above is at 6150
        assert result["price"] == 6150.0
        assert result["distance"] == 30.0  # 6150 - 6120
        assert result["side"] == "below"  # Price is below the level

    def test_no_support_when_all_levels_above_price(self, qualifier: TradeAlertQualifier):
        """Returns None when no levels are below price (no support)."""
        levels = {
            "prior_rth_high": {"price": 6150.0, "ticker": "MES1"},
            "vah": {"price": 6160.0, "ticker": "MES1"},
        }
        current_price = 6100.0  # All levels are above

        result = qualifier._find_nearest_level(current_price, levels, "support", "bullish")

        assert result is None

    def test_no_resistance_when_all_levels_below_price(self, qualifier: TradeAlertQualifier):
        """Returns None when no levels are above price (no resistance)."""
        levels = {
            "settlement": {"price": 6050.0, "ticker": "MES1"},
            "val": {"price": 6040.0, "ticker": "MES1"},
        }
        current_price = 6100.0  # All levels are below

        result = qualifier._find_nearest_level(current_price, levels, "resistance", "bullish")

        assert result is None

    def test_direction_parameter_is_ignored(self, qualifier: TradeAlertQualifier):
        """Direction parameter doesn't affect classification (kept for API compat)."""
        levels = {
            "settlement": {"price": 6100.0, "ticker": "MES1"},
        }
        current_price = 6120.0

        # Both bullish and bearish should return the same support level
        bullish_result = qualifier._find_nearest_level(current_price, levels, "support", "bullish")
        bearish_result = qualifier._find_nearest_level(current_price, levels, "support", "bearish")

        assert bullish_result == bearish_result

    def test_handles_legacy_level_format(self, qualifier: TradeAlertQualifier):
        """Handles levels dict with price directly (not nested dict)."""
        levels = {
            "settlement": 6100.0,  # Legacy format: price directly
            "prior_rth_high": 6150.0,
        }
        current_price = 6120.0

        support = qualifier._find_nearest_level(current_price, levels, "support", "bullish")
        resistance = qualifier._find_nearest_level(current_price, levels, "resistance", "bullish")

        assert support is not None
        assert support["name"] == "settlement"
        assert resistance is not None
        assert resistance["name"] == "prior_rth_high"


class TestZoneSupportResistance:
    """Test FVG zone support/resistance classification."""

    def test_find_nearest_zone_support_demand_below_price(self, qualifier: TradeAlertQualifier):
        """Demand zones below price act as support."""
        zones = [
            {"direction": "demand", "top": 6100.0, "bottom": 6090.0, "filled": False},  # Below
            {"direction": "supply", "top": 6160.0, "bottom": 6150.0, "filled": False},  # Above
        ]
        current_price = 6120.0

        result = qualifier._find_nearest_zone_support(current_price, zones)

        assert result is not None
        assert result["type"] == "demand"
        assert result["top"] == 6100.0
        assert result["distance"] == 20.0  # 6120 - 6100 (top of demand zone)
        assert result["depth"] == 10.0  # 6100 - 6090

    def test_find_nearest_zone_resistance_supply_above_price(self, qualifier: TradeAlertQualifier):
        """Supply zones above price act as resistance."""
        zones = [
            {"direction": "demand", "top": 6100.0, "bottom": 6090.0, "filled": False},  # Below
            {"direction": "supply", "top": 6160.0, "bottom": 6150.0, "filled": False},  # Above
        ]
        current_price = 6120.0

        result = qualifier._find_nearest_zone_resistance(current_price, zones)

        assert result is not None
        assert result["type"] == "supply"
        assert result["bottom"] == 6150.0
        assert result["distance"] == 30.0  # 6150 - 6120 (bottom of supply zone)
        assert result["depth"] == 10.0  # 6160 - 6150

    def test_ignores_filled_zones(self, qualifier: TradeAlertQualifier):
        """Filled zones are not considered for support/resistance."""
        zones = [
            {"direction": "demand", "top": 6100.0, "bottom": 6090.0, "filled": True},  # Filled!
        ]
        current_price = 6120.0

        result = qualifier._find_nearest_zone_support(current_price, zones)

        assert result is None

    def test_ignores_supply_zones_for_support(self, qualifier: TradeAlertQualifier):
        """Supply zones don't count as support (even if below price)."""
        zones = [
            {"direction": "supply", "top": 6100.0, "bottom": 6090.0, "filled": False},
        ]
        current_price = 6120.0

        result = qualifier._find_nearest_zone_support(current_price, zones)

        assert result is None

    def test_ignores_demand_zones_for_resistance(self, qualifier: TradeAlertQualifier):
        """Demand zones don't count as resistance (even if above price)."""
        zones = [
            {"direction": "demand", "top": 6160.0, "bottom": 6150.0, "filled": False},
        ]
        current_price = 6120.0

        result = qualifier._find_nearest_zone_resistance(current_price, zones)

        assert result is None


class TestZoneWeighting:
    """Test that zone adjustments are weighted by depth."""

    def test_calculate_zone_weight_small_zone(self, qualifier: TradeAlertQualifier):
        """Small zones (< 5 points) have base weight."""
        weight = qualifier._calculate_zone_weight(3.0)
        assert weight == 1.0  # Base weight

    def test_calculate_zone_weight_medium_zone(self, qualifier: TradeAlertQualifier):
        """Medium zones scale proportionally."""
        weight = qualifier._calculate_zone_weight(7.5)
        assert weight == 1.5  # 7.5 / 5.0

    def test_calculate_zone_weight_capped_at_2x(self, qualifier: TradeAlertQualifier):
        """Zone weight is capped at 2.0."""
        weight = qualifier._calculate_zone_weight(20.0)  # Very deep zone
        assert weight == 2.0  # Capped


class TestDataCompletenessAssessment:
    """Test the data completeness check for qualification trace."""

    def test_all_data_present(self, qualifier: TradeAlertQualifier):
        """Returns empty missing list when all data present."""
        levels = {"prior_rth_high": {"price": 6100.0}, "val": {"price": 6050.0}}
        conditions = {"volatility_percentile": 50, "momentum_state": "BullAccel"}
        zones: list[dict[str, Any]] = []

        result = qualifier._assess_data_completeness(levels, conditions, zones)

        assert result["missing"] == []

    def test_missing_levels(self, qualifier: TradeAlertQualifier):
        """Reports missing levels when none provided."""
        levels: dict[str, Any] = {}
        conditions = {"volatility_percentile": 50}
        zones: list[dict[str, Any]] = []

        result = qualifier._assess_data_completeness(levels, conditions, zones)

        assert "levels" in result["missing"]

    def test_missing_static_levels(self, qualifier: TradeAlertQualifier):
        """Reports missing static levels when only EMAs present."""
        levels = {
            "5m8EMA": {"price": 6100.0},  # Only dynamic level, no static
            "D21EMA": {"price": 6050.0},
        }
        conditions = {"volatility_percentile": 50}
        zones: list[dict[str, Any]] = []

        result = qualifier._assess_data_completeness(levels, conditions, zones)

        assert "static_levels" in result["missing"]

    def test_missing_conditions(self, qualifier: TradeAlertQualifier):
        """Reports missing conditions when None provided."""
        levels = {"settlement": {"price": 6100.0}}
        conditions = None
        zones: list[dict[str, Any]] = []

        result = qualifier._assess_data_completeness(levels, conditions, zones)

        assert "conditions" in result["missing"]

    def test_zones_optional(self, qualifier: TradeAlertQualifier):
        """Zones are optional - not reported as missing when empty."""
        levels = {"prior_rth_high": {"price": 6100.0}}
        conditions = {"volatility_percentile": 50}
        zones: list[dict[str, Any]] = []

        result = qualifier._assess_data_completeness(levels, conditions, zones)

        # Zones should not be in missing list
        assert "zones" not in result["missing"]


class TestPositionTickerValidation:
    """Test position ticker validation."""

    def test_valid_mes1_ticker(self):
        """MES1 is a valid position ticker."""
        from utils.instruments import validate_position_ticker

        # Should not raise
        validate_position_ticker("MES1")
        validate_position_ticker("MES1!")  # With trailing !

    def test_valid_mnq1_ticker(self):
        """MNQ1 is a valid position ticker."""
        from utils.instruments import validate_position_ticker

        # Should not raise
        validate_position_ticker("MNQ1")
        validate_position_ticker("MNQ1!")  # With trailing !

    def test_invalid_ticker_raises(self):
        """Invalid tickers raise ValueError."""
        from utils.instruments import validate_position_ticker

        with pytest.raises(ValueError, match="Invalid position ticker"):
            validate_position_ticker("SPX")

        with pytest.raises(ValueError, match="Invalid position ticker"):
            validate_position_ticker("SPY")

        with pytest.raises(ValueError, match="Invalid position ticker"):
            validate_position_ticker("ES1")

    def test_is_allowed_position_ticker(self):
        """is_allowed_position_ticker returns correct boolean."""
        from utils.instruments import is_allowed_position_ticker

        assert is_allowed_position_ticker("MES1") is True
        assert is_allowed_position_ticker("MNQ1") is True
        assert is_allowed_position_ticker("MES1!") is True
        assert is_allowed_position_ticker("SPX") is False
        assert is_allowed_position_ticker("SPY") is False
