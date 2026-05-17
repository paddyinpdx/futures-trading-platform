"""
Trade Alert Qualification Scenario Tests

These tests verify the trade alert qualification mechanism produces
sensible results in various market scenarios.

The qualification system evaluates trade alerts through toggleable gates:
1. BB %B Trend: Blocks FVGREV when %B average is extreme (trending regime)
2. FVGREV Power Candle Negation: Always-on filter for FVGREV setups

All gates disabled by default. Missing data = gate passes (permissive).
"""

import pytest
from datetime import datetime
from typing import Any, cast

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for qualification tests")

from constants.market import PT_TZ
from domain.types import MarketConditionsDict, ParsedTradeAlertDict, QualificationConfigDict
from services.trading._qualification import TradeAlertQualificationResult, TradeAlertQualifier

PT = PT_TZ
ALERT_TIME = PT.localize(datetime(2026, 1, 6, 8, 0))


def _make_qualifier(gates_config: dict[str, Any] | None = None) -> TradeAlertQualifier:
    """Create a qualifier with the given gates config."""
    config: dict[str, Any] = {}
    if gates_config is not None:
        config["gates"] = gates_config
    return TradeAlertQualifier(cast(QualificationConfigDict, config), PT)


def _qualify(
    qualifier: TradeAlertQualifier,
    direction: str = "bullish",
    price: float = 6000.0,
    levels: dict[str, Any] | None = None,
    market_conditions: dict[str, Any] | None = None,
    fvg_zones: list[Any] | None = None,
    alert_source: str = "",
    level_ticker: str = "MES",
    price_series: list[tuple[datetime, float]] | None = None,
) -> TradeAlertQualificationResult:
    """Run qualification with sensible defaults."""
    alert: dict[str, Any] = {"direction": direction, "price": price, "source": alert_source}
    return qualifier.process(
        cast(ParsedTradeAlertDict, alert),
        levels or {},
        price,
        level_ticker=level_ticker,
        fvg_zones=fvg_zones,
        market_conditions=cast(MarketConditionsDict, market_conditions)
        if market_conditions
        else None,
        alert_time=ALERT_TIME,
        price_series=price_series,
    )


class TestNoGatesBaseline:
    """With no gates enabled, every alert qualifies regardless of market context."""

    def test_bullish_alert_qualifies(self):
        q = _make_qualifier()
        result = _qualify(q, direction="bullish")
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_bearish_alert_qualifies(self):
        q = _make_qualifier()
        result = _qualify(q, direction="bearish")
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_alert_always_qualifies_with_no_gates(self):
        q = _make_qualifier()
        result = _qualify(q, direction="bullish")
        assert result.action == "trade"


class TestMultipleGatesScenarios:
    """No gates enabled baseline still qualifies."""

    def test_no_gates_qualifies(self):
        """Empty gate config → trade qualifies, trace included."""
        q = _make_qualifier({})
        result = _qualify(q, direction="bullish")
        assert result.action == "trade"
        assert result.skip_reason is None
        assert result.qualification_trace is not None


class TestResultContainsNearestLevels:
    """Tests that qualification results include nearest_support and nearest_resistance."""

    def test_qualified_result_has_nearest_support(self):
        """Qualified result should include nearest_support when levels exist."""
        q = _make_qualifier()
        levels = {
            "settlement": {"price": 5990.0, "display_name": "Settlement"},
            "prior_rth_high": {"price": 6020.0, "display_name": "Prior RTH High"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"
        assert result.nearest_support is not None
        assert result.nearest_support["name"] == "settlement"
        assert result.nearest_support["price"] == 5990.0

    def test_qualified_result_has_nearest_resistance(self):
        """Qualified result should include nearest_resistance when levels exist."""
        q = _make_qualifier()
        levels = {
            "settlement": {"price": 5990.0, "display_name": "Settlement"},
            "prior_rth_high": {"price": 6020.0, "display_name": "Prior RTH High"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"
        assert result.nearest_resistance is not None
        assert result.nearest_resistance["name"] == "prior_rth_high"
        assert result.nearest_resistance["price"] == 6020.0


class TestFindNearestLevelContinueVsBreak:
    """Kill mutant: `if not level_price: continue` → `break` in _find_nearest_level."""

    def test_first_level_no_price_second_valid(self):
        """First level has None price → should skip it, not abort the loop.

        With `break`, the loop exits on the first None-price level,
        missing all subsequent valid levels.
        """
        q = _make_qualifier()
        levels = {
            "broken_level": {"price": None, "display_name": "Broken"},
            "settlement": {"price": 5990.0, "display_name": "Settlement"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.nearest_support is not None
        assert result.nearest_support["name"] == "settlement"

    def test_first_level_zero_price_second_valid(self):
        """First level has 0 price (falsy) → should skip, find second."""
        q = _make_qualifier()
        levels = {
            "zero_level": {"price": 0, "display_name": "Zero"},
            "prior_rth_high": {"price": 6020.0, "display_name": "Prior RTH High"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.nearest_resistance is not None
        assert result.nearest_resistance["name"] == "prior_rth_high"
