"""
Trade Alert Qualification Scenario Tests

These tests verify the trade alert qualification mechanism produces
sensible results in various market scenarios.

The qualification system evaluates trade alerts through toggleable gates:
1. Opposing Zone Wall: Blocks trades into healthy opposing FVG zones
2. Conviction Fading: Blocks REV/REVM trades when opposing conviction is not fading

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
    price_series: list[Any] | None = None,
) -> TradeAlertQualificationResult:
    """Run qualification with sensible defaults."""
    alert: dict[str, Any] = {"direction": direction, "price": price}
    return qualifier.process(
        cast(ParsedTradeAlertDict, alert),
        levels or {},
        price,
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


class TestLevelCongestionScenarios:
    """Tier-aware level congestion gate — toggleable."""

    def _q(self) -> TradeAlertQualifier:
        return _make_qualifier({"level_congestion": {"enabled": True}})

    def test_tier1_above_blocks_bullish(self):
        """Daily MA (Tier 1) within 10 pts above blocks bullish."""
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")
        assert "D8EMA" in (result.skip_reason or "")

    def test_tier2_above_blocks_bullish(self):
        """Prior RTH high (Tier 2) within 10 pts blocks bullish."""
        levels = {"prior_rth_high": {"price": 6005.0, "display_name": "Prior RTH High"}}
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_tier2_below_blocks_bearish(self):
        """Settlement (Tier 2) within 10 pts below blocks bearish."""
        levels = {"settlement": {"price": 5993.0, "display_name": "Settlement"}}
        result = _qualify(self._q(), direction="bearish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_tier1_beyond_10pts_passes(self):
        """Daily MA beyond 10 pts should not block."""
        levels = {"D8EMA": {"price": 6015.0, "display_name": "D8EMA"}}
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_single_tier3_does_not_block(self):
        """Single Tier 3 level (on_high) within 10 pts — not enough for cluster."""
        levels = {"on_high": {"price": 6005.0, "display_name": "ON High"}}
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_tier3_cluster_blocks(self):
        """2 Tier 3 levels within 5 pts of each other, center within 10 pts — blocks."""
        levels = {
            "on_high": {"price": 6006.0, "display_name": "ON High"},
            "rvw_w": {"price": 6009.0, "display_name": "Weekly VWAP"},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_tier3_cluster_center_beyond_10pts_passes(self):
        """Tier 3 cluster with center beyond 10 pts does not block."""
        levels = {
            "on_high": {"price": 6012.0, "display_name": "ON High"},
            "rvw_w": {"price": 6015.0, "display_name": "Weekly VWAP"},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_support_levels_dont_block_bullish(self):
        """Tier 2 level below entry is not opposing for bullish trades."""
        levels = {"prior_rth_low": {"price": 5995.0, "display_name": "Prior RTH Low"}}
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_resistance_levels_dont_block_bearish(self):
        """Tier 2 level above entry is not opposing for bearish trades."""
        levels = {"prior_rth_high": {"price": 6005.0, "display_name": "Prior RTH High"}}
        result = _qualify(self._q(), direction="bearish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_no_levels_passes(self):
        """No levels at all = gate passes."""
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels={})
        assert result.action == "trade"

    def test_ineligible_level_names_ignored(self):
        """Non-eligible level names (like intraday MAs) don't trigger congestion."""
        levels = {
            "5m8EMA": {"price": 6005.0, "display_name": "5m8EMA"},
            "random": {"price": 6008.0, "display_name": "Random"},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_disabled_gate_passes_with_tier1_nearby(self):
        """Disabled congestion gate passes even with Tier 1 level nearby."""
        q = _make_qualifier()  # No gates enabled
        levels = {"D8EMA": {"price": 6005.0, "display_name": "D8EMA"}}
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"


class TestMultipleGatesScenarios:
    """Multiple gates enabled: first failing gate blocks, all pass = trade."""

    def test_all_gates_pass_qualifies(self):
        """All gates enabled but all conditions are favorable."""
        q = _make_qualifier(
            {
                "opposing_zone_wall": {"enabled": True, "min_health": 0.5, "max_distance": 30.0},
                "conviction_fading": {"enabled": True},
            }
        )
        result = _qualify(
            q,
            direction="bullish",
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_qualification_trace_present_on_trade(self):
        """Successful qualification includes a trace."""
        q = _make_qualifier(
            {
                "opposing_zone_wall": {"enabled": True, "min_health": 0.5, "max_distance": 30.0},
            }
        )
        result = _qualify(
            q,
            direction="bullish",
        )
        assert result.action == "trade"
        assert result.qualification_trace is not None

    def test_qualification_trace_present_on_skip(self):
        """Blocked qualification includes a trace."""
        q = _make_qualifier(
            {
                "opposing_zone_wall": {"enabled": True, "min_health": 0.5, "max_distance": 30.0},
            }
        )
        pt_tz = PT
        zone_created = pt_tz.localize(datetime(2026, 1, 6, 7, 0))
        fvg_zones = [
            {"direction": "supply", "top": 6020.0, "bottom": 6010.0, "created_at": zone_created},
        ]
        result = _qualify(
            q,
            direction="bullish",
            fvg_zones=fvg_zones,
        )
        assert result.action == "skip"
        assert result.qualification_trace is not None
