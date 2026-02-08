"""
Trade Alert Qualification Scenario Tests

These tests verify the trade alert qualification mechanism produces
sensible results in various market scenarios.

The qualification system evaluates trade alerts through toggleable gates:
1. Ranging Market: Blocks trades during sideways price action
2. Opposing Zone Wall: Blocks trades into healthy opposing FVG zones
3. Freight Train: Blocks trades against strong momentum
4. Level Congestion: Blocks trades with many opposing levels nearby

All gates disabled by default. Missing data = gate passes (permissive).
"""

import pytest
from datetime import datetime
from typing import Any, cast

import pytz

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for qualification tests")

from domain.types import MarketConditionsDict, ParsedTradeAlertDict, QualificationConfigDict
from services.trading._qualification import TradeAlertQualificationResult, TradeAlertQualifier

PT = pytz.timezone("America/Los_Angeles")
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

    def test_freight_train_conditions_ignored_when_gate_disabled(self):
        """BearAccel momentum present but freight_train gate is off."""
        q = _make_qualifier()
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"momentum_state": "BearAccel"},
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_ranging_market_ignored_when_gate_disabled(self):
        """Ranging price_structure present but ranging_market gate is off."""
        q = _make_qualifier()
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"price_structure": "Ranging"},
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_level_congestion_ignored_when_gate_disabled(self):
        """Many opposing levels present but level_congestion gate is off."""
        q = _make_qualifier()
        levels = {
            "r1": {"price": 6005.0, "display_name": "R1"},
            "r2": {"price": 6010.0, "display_name": "R2"},
            "r3": {"price": 6015.0, "display_name": "R3"},
        }
        result = _qualify(q, direction="bullish", levels=levels)
        assert result.action == "trade"


class TestRangingMarketScenarios:
    """With ranging_market gate enabled, block trades during sideways price action."""

    def test_ranging_blocks_bullish(self):
        q = _make_qualifier({"ranging_market": {"enabled": True}})
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"price_structure": "Ranging"},
        )
        assert result.action == "skip"
        assert result.skip_reason == "ranging_market"
        assert "gate:ranging_market:blocked" in result.tags

    def test_ranging_blocks_bearish(self):
        q = _make_qualifier({"ranging_market": {"enabled": True}})
        result = _qualify(
            q,
            direction="bearish",
            market_conditions={"price_structure": "Ranging"},
        )
        assert result.action == "skip"
        assert result.skip_reason == "ranging_market"

    def test_trending_up_passes(self):
        q = _make_qualifier({"ranging_market": {"enabled": True}})
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"price_structure": "TrendingUp"},
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_trending_down_passes(self):
        q = _make_qualifier({"ranging_market": {"enabled": True}})
        result = _qualify(
            q,
            direction="bearish",
            market_conditions={"price_structure": "TrendingDn"},
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_no_price_structure_data_passes(self):
        """Missing price_structure = gate passes (permissive)."""
        q = _make_qualifier({"ranging_market": {"enabled": True}})
        result = _qualify(q, direction="bullish", market_conditions={})
        assert result.action == "trade"

    def test_no_conditions_data_passes(self):
        """No market_conditions at all = gate passes (permissive)."""
        q = _make_qualifier({"ranging_market": {"enabled": True}})
        result = _qualify(q, direction="bullish")
        assert result.action == "trade"

    def test_opposing_momentum_bullish_trade_bear_accel_blocks(self):
        """Ranging + BearAccel blocks bullish trade (opposing momentum)."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True, "mode": "block_opposing_momentum_only"},
            }
        )
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={
                "price_structure": "Ranging",
                "momentum_state": "BearAccel",
            },
        )
        assert result.action == "skip"
        assert result.skip_reason == "ranging_market:BearAccel"

    def test_opposing_momentum_bearish_trade_bull_accel_blocks(self):
        """Ranging + BullAccel blocks bearish trade (opposing momentum)."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True, "mode": "block_opposing_momentum_only"},
            }
        )
        result = _qualify(
            q,
            direction="bearish",
            market_conditions={
                "price_structure": "Ranging",
                "momentum_state": "BullAccel",
            },
        )
        assert result.action == "skip"
        assert result.skip_reason == "ranging_market:BullAccel"

    def test_opposing_momentum_bullish_trade_bull_accel_passes(self):
        """Ranging + BullAccel passes bullish trade (aligned momentum)."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True, "mode": "block_opposing_momentum_only"},
            }
        )
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={
                "price_structure": "Ranging",
                "momentum_state": "BullAccel",
            },
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_opposing_momentum_bearish_trade_bear_accel_passes(self):
        """Ranging + BearAccel passes bearish trade (aligned momentum)."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True, "mode": "block_opposing_momentum_only"},
            }
        )
        result = _qualify(
            q,
            direction="bearish",
            market_conditions={
                "price_structure": "Ranging",
                "momentum_state": "BearAccel",
            },
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_opposing_momentum_decel_passes(self):
        """Ranging + BearDecel passes (no acceleration = no block)."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True, "mode": "block_opposing_momentum_only"},
            }
        )
        result = _qualify(
            q,
            direction="bearish",
            market_conditions={
                "price_structure": "Ranging",
                "momentum_state": "BearDecel",
            },
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_backward_compat_require_acceleration_maps_to_block_opposing_momentum_only(self):
        """Old require_acceleration: true config still works via block_opposing_momentum_only mode."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True, "require_acceleration": True},
            }
        )
        # Bullish trade + BearAccel = opposing → blocked
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={
                "price_structure": "Ranging",
                "momentum_state": "BearAccel",
            },
        )
        assert result.action == "skip"
        assert result.skip_reason == "ranging_market:BearAccel"


class TestFreightTrainScenarios:
    """With freight_train gate enabled, block trades against strong momentum."""

    def test_bullish_into_bear_accel_blocks(self):
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"momentum_state": "BearAccel"},
        )
        assert result.action == "skip"
        assert "freight_train" in (result.skip_reason or "")
        assert "BearAccel" in (result.skip_reason or "")

    def test_bearish_into_bull_accel_blocks(self):
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(
            q,
            direction="bearish",
            market_conditions={"momentum_state": "BullAccel"},
        )
        assert result.action == "skip"
        assert "freight_train" in (result.skip_reason or "")
        assert "BullAccel" in (result.skip_reason or "")

    def test_bullish_into_bull_accel_passes(self):
        """Aligned momentum: bullish trade + BullAccel = good."""
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"momentum_state": "BullAccel"},
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_bearish_into_bear_accel_passes(self):
        """Aligned momentum: bearish trade + BearAccel = good."""
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(
            q,
            direction="bearish",
            market_conditions={"momentum_state": "BearAccel"},
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_bull_decel_passes(self):
        """Deceleration is not a freight train."""
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(
            q,
            direction="bearish",
            market_conditions={"momentum_state": "BullDecel"},
        )
        assert result.action == "trade"

    def test_bear_decel_passes(self):
        """Deceleration is not a freight train."""
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"momentum_state": "BearDecel"},
        )
        assert result.action == "trade"

    def test_no_conditions_data_passes(self):
        """No market_conditions = gate passes (permissive)."""
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(q, direction="bullish")
        assert result.action == "trade"

    def test_no_momentum_state_passes(self):
        """market_conditions present but no momentum_state = gate passes."""
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"price_structure": "TrendingUp"},
        )
        assert result.action == "trade"


class TestLevelCongestionScenarios:
    """With level_congestion gate enabled, block trades with many opposing levels nearby."""

    def test_three_resistance_levels_blocks_bullish(self):
        """Default min_opposing_levels=3: 3 resistance levels blocks bullish."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {
            "r1": {"price": 6005.0, "display_name": "R1"},
            "r2": {"price": 6010.0, "display_name": "R2"},
            "r3": {"price": 6015.0, "display_name": "R3"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_two_resistance_levels_passes_bullish(self):
        """2 opposing levels is below default threshold of 3."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {
            "r1": {"price": 6005.0, "display_name": "R1"},
            "r2": {"price": 6010.0, "display_name": "R2"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_three_support_levels_blocks_bearish(self):
        """3 support levels below price blocks a bearish trade."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {
            "s1": {"price": 5995.0, "display_name": "S1"},
            "s2": {"price": 5990.0, "display_name": "S2"},
            "s3": {"price": 5985.0, "display_name": "S3"},
        }
        result = _qualify(q, direction="bearish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_support_levels_dont_block_bullish(self):
        """Support levels are aligned for bullish, not opposing."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {
            "s1": {"price": 5995.0, "display_name": "S1"},
            "s2": {"price": 5990.0, "display_name": "S2"},
            "s3": {"price": 5985.0, "display_name": "S3"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_resistance_levels_dont_block_bearish(self):
        """Resistance levels are aligned for bearish, not opposing."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {
            "r1": {"price": 6005.0, "display_name": "R1"},
            "r2": {"price": 6010.0, "display_name": "R2"},
            "r3": {"price": 6015.0, "display_name": "R3"},
        }
        result = _qualify(q, direction="bearish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_custom_threshold_three_opposing_passes(self):
        """With min_opposing_levels=4, 3 opposing levels passes."""
        q = _make_qualifier(
            {
                "level_congestion": {"enabled": True, "min_opposing_levels": 4},
            }
        )
        levels = {
            "r1": {"price": 6005.0, "display_name": "R1"},
            "r2": {"price": 6010.0, "display_name": "R2"},
            "r3": {"price": 6015.0, "display_name": "R3"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_custom_threshold_four_opposing_blocks(self):
        """With min_opposing_levels=4, 4 opposing levels blocks."""
        q = _make_qualifier(
            {
                "level_congestion": {"enabled": True, "min_opposing_levels": 4},
            }
        )
        levels = {
            "r1": {"price": 6005.0, "display_name": "R1"},
            "r2": {"price": 6010.0, "display_name": "R2"},
            "r3": {"price": 6015.0, "display_name": "R3"},
            "r4": {"price": 6018.0, "display_name": "R4"},
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_levels_beyond_scan_distance_not_counted(self):
        """Levels outside scan_distance are not counted as opposing."""
        q = _make_qualifier(
            {
                "level_congestion": {"enabled": True, "scan_distance": 10.0},
            }
        )
        levels = {
            "r1": {"price": 6005.0, "display_name": "R1"},  # 5 pts away - counted
            "r2": {"price": 6008.0, "display_name": "R2"},  # 8 pts away - counted
            "r3": {"price": 6025.0, "display_name": "R3"},  # 25 pts away - too far
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"  # Only 2 opposing within scan_distance

    def test_no_levels_passes(self):
        """No levels at all = gate passes."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        result = _qualify(q, direction="bullish", price=6000.0, levels={})
        assert result.action == "trade"


class TestMultipleGatesScenarios:
    """Multiple gates enabled: first failing gate blocks, all pass = trade."""

    def test_first_failing_gate_blocks(self):
        """Ranging market gate fires before freight train gate."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True},
                "freight_train": {"enabled": True},
            }
        )
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={
                "price_structure": "Ranging",
                "momentum_state": "BearAccel",
            },
        )
        assert result.action == "skip"
        # Ranging market gate is checked first (Gate 1), so it should block
        assert result.skip_reason == "ranging_market"

    def test_all_gates_pass_qualifies(self):
        """All gates enabled but all conditions are favorable."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True},
                "freight_train": {"enabled": True},
                "level_congestion": {"enabled": True},
            }
        )
        levels = {
            "s1": {"price": 5995.0, "display_name": "S1"},  # Support, not opposing for bullish
        }
        result = _qualify(
            q,
            direction="bullish",
            levels=levels,
            market_conditions={
                "price_structure": "TrendingUp",
                "momentum_state": "BullAccel",
            },
        )
        assert result.action == "trade"
        assert result.skip_reason is None

    def test_freight_train_blocks_even_when_ranging_also_true(self):
        """
        When ranging gate is NOT enabled but freight_train IS enabled,
        freight train still blocks even though the market is also ranging.
        """
        q = _make_qualifier(
            {
                "freight_train": {"enabled": True},
            }
        )
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={
                "price_structure": "Ranging",
                "momentum_state": "BearAccel",
            },
        )
        assert result.action == "skip"
        assert "freight_train" in (result.skip_reason or "")

    def test_second_gate_blocks_when_first_passes(self):
        """Ranging passes (TrendingUp), but freight train blocks."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True},
                "freight_train": {"enabled": True},
            }
        )
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={
                "price_structure": "TrendingUp",
                "momentum_state": "BearAccel",
            },
        )
        assert result.action == "skip"
        assert "freight_train" in (result.skip_reason or "")

    def test_congestion_blocks_after_other_gates_pass(self):
        """Ranging and freight train pass, but level congestion blocks."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True},
                "freight_train": {"enabled": True},
                "level_congestion": {"enabled": True},
            }
        )
        levels = {
            "r1": {"price": 6005.0, "display_name": "R1"},
            "r2": {"price": 6010.0, "display_name": "R2"},
            "r3": {"price": 6015.0, "display_name": "R3"},
        }
        result = _qualify(
            q,
            direction="bullish",
            price=6000.0,
            levels=levels,
            market_conditions={
                "price_structure": "TrendingUp",
                "momentum_state": "BullAccel",
            },
        )
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_qualification_trace_present_on_trade(self):
        """Successful qualification includes a trace."""
        q = _make_qualifier(
            {
                "ranging_market": {"enabled": True},
                "freight_train": {"enabled": True},
            }
        )
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={
                "price_structure": "TrendingUp",
                "momentum_state": "BullAccel",
            },
        )
        assert result.action == "trade"
        assert result.qualification_trace is not None

    def test_qualification_trace_present_on_skip(self):
        """Blocked qualification includes a trace."""
        q = _make_qualifier({"freight_train": {"enabled": True}})
        result = _qualify(
            q,
            direction="bullish",
            market_conditions={"momentum_state": "BearAccel"},
        )
        assert result.action == "skip"
        assert result.qualification_trace is not None
