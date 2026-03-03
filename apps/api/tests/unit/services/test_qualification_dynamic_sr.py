"""
Unit tests for dynamic support/resistance classification in qualification.

Tests the changes from Jan 2026 to fix the ticker mismatch issue:
- _find_nearest_level() now uses dynamic classification (not hardcoded lists)
- _find_nearest_zone_support/resistance for FVG zones
- _trace_data_completeness for trace step
- Position ticker validation
"""

from typing import Optional

import pytest

from constants.market import PT_TZ
from domain.types import FVGZoneDict, MarketConditionsDict, QualificationConfigDict
from services.trading._qualification import LevelsDict, TradeAlertQualifier
from utils.trace_builder import QualificationTrace


@pytest.fixture
def qualifier():
    """Create a TradeAlertQualifier instance for testing."""
    config: QualificationConfigDict = {}
    return TradeAlertQualifier(config, PT_TZ)


class TestDynamicSupportResistanceClassification:
    """Test that support/resistance is classified dynamically by price position."""

    def test_find_nearest_support_level_below_price(self, qualifier: TradeAlertQualifier):
        """Support levels are those BELOW current price."""
        levels: LevelsDict = {
            "settlement": {"price": 6100.0, "ticker": "MES"},  # Below price - support
            "prior_rth_high": {"price": 6150.0, "ticker": "MES"},  # Above price - resistance
            "poc": {"price": 6090.0, "ticker": "MES"},  # Below price - support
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
        levels: LevelsDict = {
            "settlement": {"price": 6100.0, "ticker": "MES"},  # Below price - support
            "prior_rth_high": {"price": 6150.0, "ticker": "MES"},  # Above price - resistance
            "on_high": {"price": 6160.0, "ticker": "MES"},  # Above price - resistance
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
        levels: LevelsDict = {
            "prior_rth_high": {"price": 6150.0, "ticker": "MES"},
            "on_high": {"price": 6160.0, "ticker": "MES"},
        }
        current_price = 6100.0  # All levels are above

        result = qualifier._find_nearest_level(current_price, levels, "support", "bullish")

        assert result is None

    def test_no_resistance_when_all_levels_below_price(self, qualifier: TradeAlertQualifier):
        """Returns None when no levels are above price (no resistance)."""
        levels: LevelsDict = {
            "settlement": {"price": 6050.0, "ticker": "MES"},
            "poc": {"price": 6040.0, "ticker": "MES"},
        }
        current_price = 6100.0  # All levels are below

        result = qualifier._find_nearest_level(current_price, levels, "resistance", "bullish")

        assert result is None

    def test_direction_parameter_is_ignored(self, qualifier: TradeAlertQualifier):
        """Direction parameter doesn't affect classification (kept for API compat)."""
        levels: LevelsDict = {
            "settlement": {"price": 6100.0, "ticker": "MES"},
        }
        current_price = 6120.0

        # Both bullish and bearish should return the same support level
        bullish_result = qualifier._find_nearest_level(current_price, levels, "support", "bullish")
        bearish_result = qualifier._find_nearest_level(current_price, levels, "support", "bearish")

        assert bullish_result == bearish_result

    def test_handles_legacy_level_format(self, qualifier: TradeAlertQualifier):
        """Handles levels dict with price directly (not nested dict)."""
        levels: LevelsDict = {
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


class TestDataCompletenessAssessment:
    """Test the data completeness check for qualification trace."""

    def _run_trace(
        self,
        qualifier: TradeAlertQualifier,
        levels: LevelsDict,
        conditions: Optional[MarketConditionsDict],
        zones: Optional[list[FVGZoneDict]],
    ) -> str:
        """Run _trace_data_completeness and return the effect string from the trace step."""
        trace = QualificationTrace(direction="bullish")
        qualifier._trace_data_completeness(levels, conditions, zones, "MES", trace)
        assert len(trace.steps) == 1
        return trace.steps[0]["effect"]

    def test_all_data_present(self, qualifier: TradeAlertQualifier):
        """Trace shows all data available when all data present."""
        levels: LevelsDict = {"prior_rth_high": {"price": 6100.0}, "poc": {"price": 6050.0}}
        conditions: MarketConditionsDict = {
            "bull_conviction_fading": False,
            "bear_conviction_fading": True,
        }

        effect = self._run_trace(qualifier, levels, conditions, [])

        assert "✓" in effect
        assert "Missing" not in effect

    def test_missing_levels(self, qualifier: TradeAlertQualifier):
        """Reports missing levels when none provided."""
        conditions: MarketConditionsDict = {"bull_conviction_fading": False}
        effect = self._run_trace(qualifier, {}, conditions, [])

        assert "Missing" in effect
        assert "levels" in effect

    def test_missing_static_levels(self, qualifier: TradeAlertQualifier):
        """Reports missing static levels when only EMAs present."""
        levels: LevelsDict = {
            "5m8EMA": {"price": 6100.0},
            "D21EMA": {"price": 6050.0},
        }
        conditions: MarketConditionsDict = {"bull_conviction_fading": False}
        effect = self._run_trace(qualifier, levels, conditions, [])

        assert "Missing" in effect
        assert "static_levels" in effect

    def test_missing_conditions(self, qualifier: TradeAlertQualifier):
        """Reports missing conditions when None provided."""
        levels: LevelsDict = {"settlement": {"price": 6100.0}}

        effect = self._run_trace(qualifier, levels, None, [])

        assert "Missing" in effect
        assert "conditions" in effect

    def test_zones_optional(self, qualifier: TradeAlertQualifier):
        """Zones are optional - not reported as missing when empty."""
        levels: LevelsDict = {"prior_rth_high": {"price": 6100.0}}
        conditions: MarketConditionsDict = {"bull_conviction_fading": False}

        effect = self._run_trace(qualifier, levels, conditions, [])

        assert "Missing" not in effect


class TestPositionTickerValidation:
    """Test position ticker validation."""

    def test_valid_mes1_ticker(self):
        """MES is a valid position ticker."""
        from utils.instruments import validate_position_ticker

        # Should not raise
        validate_position_ticker("MES")
        validate_position_ticker("MES!")  # With trailing !

    def test_valid_mnq1_ticker(self):
        """MNQ is a valid position ticker."""
        from utils.instruments import validate_position_ticker

        # Should not raise
        validate_position_ticker("MNQ")
        validate_position_ticker("MNQ!")  # With trailing !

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

        assert is_allowed_position_ticker("MES") is True
        assert is_allowed_position_ticker("MNQ") is True
        assert is_allowed_position_ticker("MES!") is True
        assert is_allowed_position_ticker("SPX") is False
        assert is_allowed_position_ticker("SPY") is False
