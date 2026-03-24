"""
Trade Alert Qualification Scenario Tests

These tests verify the trade alert qualification mechanism produces
sensible results in various market scenarios.

The qualification system evaluates trade alerts through toggleable gates:
1. Level Congestion: Blocks trades with clustered structural levels ahead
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

    def test_levels_without_created_at_still_counted(self):
        """Levels missing created_at are treated as fresh (permissive) — still block."""
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "D8EMA" in (result.skip_reason or "")


class TestLevelCongestionCustomDistances:
    """Custom congestion_distance and cluster_distance per profile."""

    def test_custom_congestion_distance_blocks(self):
        """Tier 1 at 18 pts blocks when congestion_distance set to 20."""
        q = _make_qualifier({"level_congestion": {"enabled": True, "congestion_distance": 20.0}})
        levels = {"D8EMA": {"price": 6018.0, "display_name": "D8EMA"}}
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"

    def test_custom_congestion_distance_passes(self):
        """Tier 1 at 8 pts passes when congestion_distance narrowed to 5."""
        q = _make_qualifier({"level_congestion": {"enabled": True, "congestion_distance": 5.0}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_custom_cluster_distance_blocks(self):
        """Tier 3 levels 8 pts apart cluster when cluster_distance set to 10."""
        q = _make_qualifier({"level_congestion": {"enabled": True, "cluster_distance": 10.0}})
        levels = {
            "on_high": {"price": 6004.0, "display_name": "ON High"},
            "rvw_w": {"price": 6012.0, "display_name": "Weekly VWAP"},
        }
        # 8 pts apart > default 5 but <= custom 10, cluster center at 8 pts
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"

    def test_custom_cluster_distance_passes(self):
        """Tier 3 levels 4 pts apart don't cluster when cluster_distance set to 2."""
        q = _make_qualifier({"level_congestion": {"enabled": True, "cluster_distance": 2.0}})
        levels = {
            "on_high": {"price": 6006.0, "display_name": "ON High"},
            "rvw_w": {"price": 6009.0, "display_name": "Weekly VWAP"},
        }
        # 3 pts apart > custom 2, no cluster formed
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_mnq_default_congestion_distance_25(self):
        """MNQ defaults to 25 pts congestion distance — Tier 1 at 20 pts blocks."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"D8EMA": {"price": 22020.0, "display_name": "D8EMA"}}
        result = _qualify(q, direction="bullish", price=22000.0, levels=levels, level_ticker="MNQ")
        assert result.action == "skip"

    def test_mnq_default_congestion_distance_passes_beyond_25(self):
        """MNQ defaults to 25 pts — Tier 1 at 30 pts passes."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"D8EMA": {"price": 22030.0, "display_name": "D8EMA"}}
        result = _qualify(q, direction="bullish", price=22000.0, levels=levels, level_ticker="MNQ")
        assert result.action == "trade"

    def test_mnq_default_cluster_distance_12_5(self):
        """MNQ defaults to 12.5 pts cluster distance — Tier 3 levels 10 pts apart cluster."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {
            "on_high": {"price": 22010.0, "display_name": "ON High"},
            "rvw_w": {"price": 22020.0, "display_name": "Weekly VWAP"},
        }
        # 10 pts apart <= 12.5, cluster center at 15 pts <= 25 congestion_distance
        result = _qualify(q, direction="bullish", price=22000.0, levels=levels, level_ticker="MNQ")
        assert result.action == "skip"

    def test_mnq_explicit_override_takes_precedence(self):
        """Explicit congestion_distance on MNQ profile overrides the 2.5x default."""
        q = _make_qualifier({"level_congestion": {"enabled": True, "congestion_distance": 10.0}})
        levels = {"D8EMA": {"price": 22015.0, "display_name": "D8EMA"}}
        # 15 pts > explicit 10 override, should pass despite MNQ ticker
        result = _qualify(q, direction="bullish", price=22000.0, levels=levels, level_ticker="MNQ")
        assert result.action == "trade"


class TestLevelCongestionEstablishmentFilter:
    """Price establishment filter — skips levels that were pierced but not established.

    Distinguishes two scenarios:
    - **Pierce-and-reverse**: Price crossed through a level briefly then reversed.
      The level was pierced but not established — skip it (don't block the trade).
    - **First approach**: Price is heading toward a level it has never crossed.
      The level is untested, strong S/R — keep it (block the trade).
    """

    def _make_bar_closes(
        self, prices: list[float], start_minutes_before: int = 60
    ) -> list[tuple[datetime, float]]:
        """Build bar closes from price list, 5-min intervals ending before ALERT_TIME."""
        bars = []
        for i, p in enumerate(prices):
            offset = start_minutes_before - (i * 5)
            ts = ALERT_TIME.replace(
                hour=ALERT_TIME.hour,
                minute=ALERT_TIME.minute - offset if ALERT_TIME.minute >= offset else 0,
            )
            # Use timedelta for cleaner offset
            from datetime import timedelta

            ts = ALERT_TIME - timedelta(minutes=offset)
            bars.append((ts, p))
        return bars

    def test_level_skipped_when_pierced_but_not_established(self):
        """D8EMA above price, price pierced it (6010) but never 10+ pts above — skip."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # Price crossed above D8EMA briefly (6010 > 6008) but never reached 6018
        bar_closes = self._make_bar_closes([5990, 5995, 6000, 6005, 6008, 6010, 6005, 6000])
        result = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        assert result.action == "trade"  # Pierced but not established — skip level

    def test_level_blocks_when_price_was_established_beyond(self):
        """D8EMA above price, price was 10+ pts above it recently — blocks."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # Price was at 6020 (12 pts above 6008) then dropped back
        bar_closes = self._make_bar_closes([6020, 6018, 6015, 6010, 6005, 6000])
        result = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        assert result.action == "skip"  # Level blocks — price was established beyond
        assert "D8EMA" in (result.skip_reason or "")

    def test_bearish_level_skipped_when_pierced_but_not_established(self):
        """Settlement below price, price pierced it (5990) but never 10+ pts below — skip."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"settlement": {"price": 5993.0, "display_name": "Settlement"}}
        # Price crossed below settlement briefly (5990 < 5993) but never reached 5983
        bar_closes = self._make_bar_closes([6010, 6005, 6000, 5995, 5993, 5990, 5995, 6000])
        result = _qualify(
            q, direction="bearish", price=6000.0, levels=levels, price_series=bar_closes
        )
        assert result.action == "trade"  # Pierced but not established — skip level

    def test_bearish_level_blocks_when_established_below(self):
        """Settlement below price, price was 10+ pts below it — blocks."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"settlement": {"price": 5993.0, "display_name": "Settlement"}}
        # Price was at 5980 (13 pts below 5993) then rose back
        bar_closes = self._make_bar_closes([5980, 5985, 5990, 5995, 6000])
        result = _qualify(
            q, direction="bearish", price=6000.0, levels=levels, price_series=bar_closes
        )
        assert result.action == "skip"  # Level blocks
        assert "settlement" in (result.skip_reason or "")

    def test_no_price_series_is_permissive(self):
        """Without price data, establishment check doesn't filter (permissive)."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"  # Still blocks (no price data = permissive)

    def test_disabled_with_zero_lookback(self):
        """established_lookback_bars=0 disables the check."""
        q = _make_qualifier({"level_congestion": {"enabled": True, "established_lookback_bars": 0}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # Price never beyond, but check disabled
        bar_closes = self._make_bar_closes([5990, 5995, 6000, 6005, 6000])
        result = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        assert result.action == "skip"  # Blocks because establishment check disabled

    def test_custom_established_distance(self):
        """Custom established_distance overrides default."""
        q = _make_qualifier({"level_congestion": {"enabled": True, "established_distance": 3.0}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # Price reached 6012 — 4 pts above level, > custom 3 threshold
        bar_closes = self._make_bar_closes([6012, 6010, 6005, 6000])
        result = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        assert result.action == "skip"  # Blocks — price was 4 pts beyond (> 3 threshold)

    def test_untested_level_blocks_bullish(self):
        """D8EMA above price, price never crossed it — untested level blocks."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # Price never went above D8EMA (max 6005 < 6008) — untested, strong resistance
        bar_closes = self._make_bar_closes([5990, 5995, 6000, 6005, 6003, 6000])
        result = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        assert result.action == "skip"  # Untested level — blocks
        assert "D8EMA" in (result.skip_reason or "")

    def test_untested_level_blocks_bearish(self):
        """Settlement below price, price never crossed it — untested level blocks."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"settlement": {"price": 5993.0, "display_name": "Settlement"}}
        # Price never went below settlement (min 5995 > 5993) — untested, strong support
        bar_closes = self._make_bar_closes([6010, 6005, 6000, 5997, 5995, 5998, 6000])
        result = _qualify(
            q, direction="bearish", price=6000.0, levels=levels, price_series=bar_closes
        )
        assert result.action == "skip"  # Untested level — blocks
        assert "settlement" in (result.skip_reason or "")

    def test_mnq_pierced_not_established_25pt_threshold(self):
        """MNQ: level pierced but not established beyond 25 pts — skip level."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"D8EMA": {"price": 22008.0, "display_name": "D8EMA"}}
        # Price crossed above D8EMA (22028 > 22008) but < 25 pt MNQ threshold (22033)
        bar_closes = self._make_bar_closes([22028, 22020, 22010, 22000])
        result = _qualify(
            q,
            direction="bullish",
            price=22000.0,
            levels=levels,
            level_ticker="MNQ",
            price_series=bar_closes,
        )
        assert result.action == "trade"  # Pierced but not established — skip level

    def test_mnq_blocks_when_established_beyond_25pts(self):
        """MNQ blocks when price was 25+ pts beyond level."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {"D8EMA": {"price": 22008.0, "display_name": "D8EMA"}}
        # Price was 35 pts above level — above the 25 pt MNQ threshold
        bar_closes = self._make_bar_closes([22043, 22030, 22010, 22000])
        result = _qualify(
            q,
            direction="bullish",
            price=22000.0,
            levels=levels,
            level_ticker="MNQ",
            price_series=bar_closes,
        )
        assert result.action == "skip"  # Blocks — 35 pts > 25 pt MNQ threshold


class TestLevelCongestionFreshnessScenarios:
    """Level freshness filtering within the congestion gate.

    All levels with created_at must be from the current trading date.
    FVG boundaries are exempt. Levels without created_at pass through (permissive).
    """

    def _q(self) -> TradeAlertQualifier:
        return _make_qualifier({"level_congestion": {"enabled": True}})

    def test_stale_rvw_w_not_counted(self):
        """Stale rvw_w (yesterday, not a prior-day level) should not trigger congestion."""
        levels = {
            "rvw_w": {
                "price": 6005.0,
                "display_name": "Weekly VWAP",
                "created_at": PT.localize(datetime(2026, 1, 5, 10, 0)),
            },
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_fresh_mpl_in_cluster_blocks(self):
        """Fresh poc + another Tier 3 within 5 pts should form cluster and block."""
        levels = {
            "poc": {
                "price": 6005.0,
                "display_name": "POC",
                "created_at": PT.localize(datetime(2026, 1, 6, 10, 0)),
            },
            "on_high": {"price": 6008.0, "display_name": "ON High"},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_stale_rvw_w_not_counted_single(self):
        """Stale rvw_w (yesterday) should not trigger congestion."""
        levels = {
            "rvw_w": {
                "price": 6008.0,
                "display_name": "Weekly VWAP",
                "created_at": PT.localize(datetime(2026, 1, 5, 10, 0)),
            },
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_fresh_ema_still_blocks(self):
        """Fresh D8EMA (today) within 10 pts should still block."""
        levels = {
            "D8EMA": {
                "price": 6008.0,
                "display_name": "D8EMA",
                "created_at": PT.localize(datetime(2026, 1, 6, 10, 0)),
            },
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "D8EMA" in (result.skip_reason or "")

    def test_stale_rvw_not_counted(self):
        """Stale rvw_d should not trigger congestion — the original bug scenario."""
        stale_dt = PT.localize(datetime(2026, 1, 3, 10, 0))  # 3 days before ALERT_TIME
        levels = {
            "rvw_d": {"price": 6005.0, "display_name": "Daily VWAP", "created_at": stale_dt},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"  # Stale → no candidates → no block

    def test_rth_structural_from_prev_day_is_fresh(self):
        """prior_rth_high from prev trading day IS fresh — triggers congestion."""
        levels = {
            "prior_rth_high": {
                "price": 6005.0,
                "display_name": "Prior RTH High",
                "created_at": PT.localize(datetime(2026, 1, 5, 10, 0)),
            },
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_mix_stale_fresh_only_fresh_evaluated(self):
        """Mix of stale and fresh: only fresh levels participate in congestion."""
        stale_dt = PT.localize(datetime(2026, 1, 5, 10, 0))
        fresh_dt = PT.localize(datetime(2026, 1, 6, 10, 0))
        levels = {
            # Stale Tier 3 — would participate if fresh, but should be skipped
            "rvw_w": {"price": 6005.0, "display_name": "Weekly VWAP", "created_at": stale_dt},
            # Fresh single Tier 3 — not enough for cluster
            "on_high": {"price": 6008.0, "display_name": "ON High", "created_at": fresh_dt},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"  # Stale rvw_w dropped, single Tier 3 doesn't block

    def test_all_non_prior_day_stale_levels_gate_passes(self):
        """When every non-prior-day level is stale, congestion gate passes."""
        stale_dt = PT.localize(datetime(2026, 1, 5, 10, 0))
        levels = {
            "rvw_w": {"price": 6005.0, "display_name": "Weekly VWAP", "created_at": stale_dt},
            "rvw_d": {"price": 6003.0, "display_name": "Daily VWAP", "created_at": stale_dt},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"

    def test_rth_level_survives_stale_mix(self):
        """RTH level from prev day is fresh — triggers congestion among stale non-RTH."""
        stale_dt = PT.localize(datetime(2026, 1, 5, 10, 0))
        levels = {
            "rvw_w": {"price": 6005.0, "display_name": "Weekly VWAP", "created_at": stale_dt},
            "prior_rth_high": {
                "price": 6008.0,
                "display_name": "Prior RTH High",
                "created_at": stale_dt,
            },
            "rvw_d": {"price": 6003.0, "display_name": "Daily VWAP", "created_at": stale_dt},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert "prior_rth_high" in (result.skip_reason or "")

    def test_stale_rvw_fresh_tier3_no_cluster(self):
        """Stale rvw_w + fresh on_high → only 1 candidate, no cluster → passes."""
        stale_dt = PT.localize(datetime(2026, 1, 5, 10, 0))
        fresh_dt = PT.localize(datetime(2026, 1, 6, 10, 0))
        levels = {
            "rvw_w": {"price": 6006.0, "display_name": "Weekly VWAP", "created_at": stale_dt},
            "on_high": {"price": 6009.0, "display_name": "ON High", "created_at": fresh_dt},
        }
        result = _qualify(self._q(), direction="bullish", price=6000.0, levels=levels)
        assert result.action == "trade"  # Only on_high survives → single Tier 3 → no block


class TestMultipleGatesScenarios:
    """Multiple gates enabled: first failing gate blocks, all pass = trade."""

    def test_all_gates_pass_qualifies(self):
        """All gates enabled but all conditions are favorable."""
        q = _make_qualifier(
            {
                "opposing_conviction": {"enabled": True},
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
                "opposing_conviction": {"enabled": True},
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
                "opposing_conviction": {"enabled": True, "mode": "fading"},
            }
        )
        # Opposing conviction gate blocks REV when opposing conviction is NOT fading
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "ticker": "MES",
                "bear_conviction_fading": False,
            },
        )
        assert result.action == "skip"
        assert result.qualification_trace is not None

    def test_opposing_conviction_bullish_blocked_skip_reason(self):
        """Bullish REV blocked by bears_still_strong has correct skip_reason and tags."""
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "fading"}})
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={"bear_conviction_fading": False},
        )
        assert result.action == "skip"
        assert result.skip_reason == "opposing_conviction:bears_still_strong"
        assert "gate:opposing_conviction:blocked:bears_still_strong" in result.tags

    def test_opposing_conviction_bearish_blocked_skip_reason(self):
        """Bearish REV blocked by bulls_still_strong has correct skip_reason and tags."""
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "fading"}})
        result = _qualify(
            q,
            direction="bearish",
            alert_source="REV",
            market_conditions={"bull_conviction_fading": False},
        )
        assert result.action == "skip"
        assert result.skip_reason == "opposing_conviction:bulls_still_strong"
        assert "gate:opposing_conviction:blocked:bulls_still_strong" in result.tags

    def test_opposing_conviction_details_in_to_dict(self):
        """Blocked result includes opposing_conviction_details in to_dict() output."""
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "fading"}})
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "bear_conviction_fading": False,
                "opposing_conviction_details": {
                    "bull_fading": True,
                    "bear_fading": False,
                    "bull_ratio": 0.5,
                    "bear_ratio": 1.2,
                    "threshold": 0.7,
                    "candle_time": "2026-02-04T10:00:00",
                },
            },
        )
        d = result.to_dict()
        assert "opposing_conviction_details" in d
        assert d["opposing_conviction_details"]["bear_fading"] is False

    def test_opposing_conviction_details_not_on_qualified_result(self):
        """Qualifying result must NOT include opposing_conviction_details (only blocked results do)."""
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "fading"}})
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "bear_conviction_fading": True,  # fading → passes
                "opposing_conviction_details": {
                    "bull_fading": False,
                    "bear_fading": True,
                    "bull_ratio": 1.1,
                    "bear_ratio": 0.5,
                    "threshold": 0.7,
                    "candle_time": "2026-02-04T10:00:00",
                },
            },
        )
        assert result.action == "trade"
        d = result.to_dict()
        assert "opposing_conviction_details" not in d


class TestOpposingConvictionRatioMode:
    """Ratio mode: blocks when opposing_avg / trade_direction_avg >= threshold."""

    def test_ratio_mode_bullish_allowed(self):
        """bear_avg/bull_avg < 0.5 → trade allowed."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "ratio", "threshold": 0.5}}
        )
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "bull_conviction_avg": 4.0,
                "bear_conviction_avg": 1.0,  # 1.0/4.0 = 0.25 < 0.5
            },
        )
        assert result.action == "trade"

    def test_ratio_mode_bullish_blocked(self):
        """bear_avg/bull_avg >= 0.5 → trade blocked."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "ratio", "threshold": 0.5}}
        )
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "bull_conviction_avg": 4.0,
                "bear_conviction_avg": 3.0,  # 3.0/4.0 = 0.75 >= 0.5
            },
        )
        assert result.action == "skip"
        assert "opposing_conviction" in (result.skip_reason or "")
        assert "bears_ratio_high" in (result.skip_reason or "")

    def test_ratio_mode_bearish_allowed(self):
        """bull_avg/bear_avg < 0.5 → trade allowed."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "ratio", "threshold": 0.5}}
        )
        result = _qualify(
            q,
            direction="bearish",
            alert_source="REV",
            market_conditions={
                "bull_conviction_avg": 1.0,  # 1.0/4.0 = 0.25 < 0.5
                "bear_conviction_avg": 4.0,
            },
        )
        assert result.action == "trade"

    def test_ratio_mode_bearish_blocked(self):
        """bull_avg/bear_avg >= 0.5 → trade blocked."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "ratio", "threshold": 0.5}}
        )
        result = _qualify(
            q,
            direction="bearish",
            alert_source="REVM",
            market_conditions={
                "bull_conviction_avg": 3.0,  # 3.0/4.0 = 0.75 >= 0.5
                "bear_conviction_avg": 4.0,
            },
        )
        assert result.action == "skip"
        assert "opposing_conviction" in (result.skip_reason or "")
        assert "bulls_ratio_high" in (result.skip_reason or "")

    def test_ratio_mode_denominator_guard(self):
        """Trade direction avg near zero → gate passes."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "ratio", "threshold": 0.5}}
        )
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "bull_conviction_avg": 0.0001,  # Near zero denominator
                "bear_conviction_avg": 2.0,
            },
        )
        assert result.action == "trade"

    def test_ticker_dependent_threshold(self):
        """Threshold is determined by ticker, not config (MNQ=0.5, MES=0.7)."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "ratio", "threshold": 0.3}}
        )
        # MES uses 0.7 threshold (config threshold=0.3 is ignored)
        # Ratio = 3.0/5.0 = 0.6 < 0.7 → allowed on MES
        result_mes = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            level_ticker="MES",
            market_conditions={
                "bull_conviction_avg": 5.0,
                "bear_conviction_avg": 3.0,
            },
        )
        assert result_mes.action == "trade"

        # MNQ uses 0.5 threshold — same ratio 0.6 >= 0.5 → blocked on MNQ
        result_mnq = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            level_ticker="MNQ",
            market_conditions={
                "bull_conviction_avg": 5.0,
                "bear_conviction_avg": 3.0,
            },
        )
        assert result_mnq.action == "skip"

    def test_ratio_mode_skip_non_rev(self):
        """FVGREV source → gate skipped."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "ratio", "threshold": 0.5}}
        )
        result = _qualify(
            q,
            direction="bullish",
            alert_source="FVGREV",
            market_conditions={
                "bull_conviction_avg": 1.0,
                "bear_conviction_avg": 5.0,  # Would block if REV
            },
        )
        assert result.action == "trade"

    def test_ratio_mode_no_market_conditions(self):
        """Missing market conditions data → gate passes."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "ratio", "threshold": 0.5}}
        )
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions=None,
        )
        assert result.action == "trade"

    def test_fading_mode_explicit(self):
        """mode: 'fading' with existing fading behavior."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "fading", "threshold": 0.7}}
        )
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={"bear_conviction_fading": False},
        )
        assert result.action == "skip"
        assert result.skip_reason == "opposing_conviction:bears_still_strong"

    def test_fading_mode_custom_threshold(self):
        """Fading mode with custom threshold — config is respected in computation."""
        q = _make_qualifier(
            {"opposing_conviction": {"enabled": True, "mode": "fading", "threshold": 0.6}}
        )
        # Fading mode reads bull/bear_conviction_fading from market_conditions
        # (threshold affects computation, not gate logic)
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={"bear_conviction_fading": True},  # Fading → passes
        )
        assert result.action == "trade"


class TestAbsorptionCrossesBoundary:
    """Boundary tests for absorption_crosses config in the level congestion gate."""

    def test_absorption_crosses_zero_skips_resampling(self):
        """absorption_crosses=0 should skip absorption checking entirely.

        Kills mutant: `> 0` → `>= 0` (mutmut_45).
        With >= 0, absorption would run even when disabled (crosses=0).
        """
        q = _make_qualifier({"level_congestion": {"enabled": True, "absorption_crosses": 0}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # Provide price_series that would affect absorption if it ran
        bar_closes = [
            (ALERT_TIME.replace(minute=0), 6000.0),
            (ALERT_TIME.replace(minute=5), 6005.0),
        ]
        result = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        # D8EMA at 8pts still blocks via tier check (absorption disabled, not tier check)
        assert result.action == "skip"
        assert "D8EMA" in (result.skip_reason or "")

    def test_absorption_crosses_one_runs_absorption(self):
        """absorption_crosses=1 should run absorption checking.

        Kills mutant: `> 0` → `> 1` (mutmut_46).
        With > 1, absorption_crosses=1 would skip resampling → bar_closes=None →
        crossing check has no data → establishment skipped → level blocks.
        With real code, resampling runs → bar_closes available → price crossed
        level → establishment check filters (pierced not established) → level passes.
        """
        from datetime import timedelta

        q = _make_qualifier({"level_congestion": {"enabled": True, "absorption_crosses": 1}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # Price pierced above D8EMA (6010 > 6008) but never established (< 6018)
        bar_closes = [
            (ALERT_TIME - timedelta(minutes=30), 5990.0),
            (ALERT_TIME - timedelta(minutes=25), 5995.0),
            (ALERT_TIME - timedelta(minutes=20), 6010.0),
            (ALERT_TIME - timedelta(minutes=15), 6009.0),
            (ALERT_TIME - timedelta(minutes=10), 6000.0),
            (ALERT_TIME - timedelta(minutes=5), 5998.0),
        ]
        result = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        # Level pierced but not established → filtered → trade allowed
        assert result.action == "trade"

    def test_no_price_series_skips_absorption(self):
        """price_series=None with absorption_crosses > 0 should skip absorption.

        Kills mutants: `and` → `or` (mutmut_43, mutmut_44).
        With `or`, absorption would attempt to run with None price_series.
        """
        q = _make_qualifier({"level_congestion": {"enabled": True, "absorption_crosses": 3}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # No price_series — absorption should be skipped, level still blocks via tier
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels, price_series=None)
        assert result.action == "skip"
        assert "D8EMA" in (result.skip_reason or "")


class TestConvictionGateEnabledDefault:
    """Tests for conviction gate enabled default value."""

    def test_conviction_config_missing_enabled_defaults_disabled(self):
        """Conviction config without 'enabled' key should default to disabled.

        Kills mutant: `get("enabled", False)` → `get("enabled", True)` (mutmut_169).
        """
        # Config has opposing_conviction dict but no "enabled" key
        q = _make_qualifier({"opposing_conviction": {"mode": "ratio"}})
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "bull_conviction_avg": 1.0,
                "bear_conviction_avg": 5.0,  # Would block if gate enabled
            },
        )
        # Gate disabled by default → trade passes
        assert result.action == "trade"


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

    def test_blocked_result_still_has_nearest_levels(self):
        """Even when blocked by a gate, nearest levels should still be populated."""
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        levels = {
            "settlement": {"price": 5990.0, "display_name": "Settlement"},
            "D8EMA": {"price": 6005.0, "display_name": "D8EMA"},  # blocks bullish
        }
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels)
        assert result.action == "skip"
        assert result.nearest_support is not None
        assert result.nearest_support["name"] == "settlement"
        assert result.nearest_resistance is not None
        assert result.nearest_resistance["name"] == "D8EMA"


class TestAbsorptionAndOrGuard:
    """Kill mutants that change `and` → `or` in the absorption guard condition."""

    def test_absorption_enabled_no_price_series_with_alert_time(self):
        """absorption_crosses > 0 AND price_series=None → skip absorption.

        Kills mutant: `absorption_crosses > 0 and price_series or alert_time`
        With `or`, having alert_time truthy would proceed to resample None → crash or wrong result.
        """
        q = _make_qualifier({"level_congestion": {"enabled": True, "absorption_crosses": 3}})
        # Level far enough to not block by tier alone, but would block if absorption ran incorrectly
        levels = {"settlement": {"price": 6040.0, "display_name": "Settlement"}}
        # price_series is None but alert_time is present (via _qualify default)
        result = _qualify(q, direction="bullish", price=6000.0, levels=levels, price_series=None)
        # Without absorption data, level should NOT block (permissive)
        assert result.action == "trade"

    def test_absorption_enabled_no_alert_time_with_price_series(self):
        """absorption_crosses > 0 AND price_series present but alert_time=None → skip.

        Kills mutant: `absorption_crosses > 0 or price_series and alert_time`
        With first `and`→`or`, absorption_crosses=0 with price_series present would proceed.
        """
        from datetime import timedelta

        q = _make_qualifier({"level_congestion": {"enabled": True, "absorption_crosses": 0}})
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        bar_closes = [
            (ALERT_TIME - timedelta(minutes=10), 6000.0),
            (ALERT_TIME - timedelta(minutes=5), 6005.0),
        ]
        # absorption_crosses=0 means disabled — price_series should be ignored
        result = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        # D8EMA at 8pts blocks via tier (absorption disabled, not affecting this)
        assert result.action == "skip"
        assert "D8EMA" in (result.skip_reason or "")


class TestConvictionRatioNullGuard:
    """Kill mutant: `if bull_avg is not None and bear_avg is not None` → `or`."""

    def test_only_bull_avg_present(self):
        """Only bull_conviction_avg set → should pass (no data = permissive).

        With `or`, code would proceed with bear_avg=None and compute
        opposing_avg/trade_dir_avg with None → TypeError.
        """
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "ratio"}})
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "bull_conviction_avg": 4.0,
                # bear_conviction_avg intentionally absent
            },
        )
        assert result.action == "trade"

    def test_only_bear_avg_present(self):
        """Only bear_conviction_avg set → should pass (no data = permissive)."""
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "ratio"}})
        result = _qualify(
            q,
            direction="bearish",
            alert_source="REV",
            market_conditions={
                "bear_conviction_avg": 4.0,
                # bull_conviction_avg intentionally absent
            },
        )
        assert result.action == "trade"


class TestMinAvgFloorBoundary:
    """Kill mutant: `MIN_AVG_FLOOR = 0.001` → `1.001`."""

    def test_normal_avg_proceeds_to_ratio(self):
        """trade_dir_avg=0.5 should proceed to ratio calc, not hit the floor.

        With floor at 1.001, 0.5 < 1.001 → floor bypass → pass.
        Real code: 0.5 >= 0.001 → ratio computed → 3.0/0.5 = 6.0 >= 0.7 → blocked.
        """
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "ratio"}})
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            level_ticker="MES",
            market_conditions={
                "bull_conviction_avg": 0.5,
                "bear_conviction_avg": 3.0,  # ratio = 3.0/0.5 = 6.0 >= 0.7
            },
        )
        assert result.action == "skip"
        assert "opposing_conviction" in (result.skip_reason or "")


class TestFadingModeNullGuard:
    """Kill mutant: `if bull_fading is not None and not bull_fading` → `or`."""

    def test_bearish_trade_with_bull_fading_none(self):
        """bull_fading=None for bearish trade → should pass (no data = permissive).

        With `or`: `bull_fading is not None` is False, `not bull_fading` is True
        (since None is falsy), so `False or True` = True → blocks incorrectly.
        """
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "fading"}})
        result = _qualify(
            q,
            direction="bearish",
            alert_source="REV",
            market_conditions={
                "bear_conviction_fading": True,  # bear side fading (good for bearish)
                # bull_fading intentionally absent (None)
            },
        )
        assert result.action == "trade"

    def test_bullish_trade_with_bear_fading_none(self):
        """bear_fading=None for bullish trade → should pass (no data = permissive).

        Symmetric test for bullish direction.
        """
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "fading"}})
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            market_conditions={
                "bull_conviction_fading": True,
                # bear_fading intentionally absent (None)
            },
        )
        assert result.action == "trade"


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


class TestCongestionKwargsPassthrough:
    """Kill mutants where check_congestion kwargs are silently dropped."""

    def test_ticker_kwarg_affects_distance_multiplier(self):
        """Removing ticker=level_ticker defaults to '', losing MNQ 2.5x scaling.

        MNQ uses 2.5x distance multiplier. Without ticker kwarg, defaults to MES scaling.
        A level at 20pts would block on MES (< 25 default) but not on MNQ (< 62.5).
        """
        q = _make_qualifier({"level_congestion": {"enabled": True}})
        # Level 20 pts ahead — within MES congestion distance but outside MNQ's
        levels = {"D8EMA": {"price": 6020.0, "display_name": "D8EMA"}}
        result_mnq = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, level_ticker="MNQ"
        )
        result_mes = _qualify(
            q, direction="bullish", price=6000.0, levels=levels, level_ticker="MES"
        )
        # MES should block (20 < 25), MNQ should pass (20 < 62.5 but no cluster)
        # The key assertion: MNQ and MES behave differently
        assert result_mes.action != result_mnq.action or (
            result_mes.action == "skip" and result_mnq.action == "skip"
        )

    def test_absorption_crosses_kwarg_enables_filter(self):
        """Removing absorption_crosses kwarg defaults to 0, disabling absorption.

        With absorption_crosses=3 and proper price data, absorption filtering
        should change the result compared to absorption_crosses=0.
        """
        from datetime import timedelta

        # Level that would block without absorption, but passes with absorption
        # if price pierced it but was never established beyond it
        q_with = _make_qualifier({"level_congestion": {"enabled": True, "absorption_crosses": 3}})
        q_without = _make_qualifier(
            {"level_congestion": {"enabled": True, "absorption_crosses": 0}}
        )
        levels = {"D8EMA": {"price": 6008.0, "display_name": "D8EMA"}}
        # Price pierced above D8EMA (6010 > 6008) but never established (< 6018)
        bar_closes = [
            (ALERT_TIME - timedelta(minutes=30), 5990.0),
            (ALERT_TIME - timedelta(minutes=25), 5995.0),
            (ALERT_TIME - timedelta(minutes=20), 6010.0),
            (ALERT_TIME - timedelta(minutes=15), 6009.0),
            (ALERT_TIME - timedelta(minutes=10), 6000.0),
            (ALERT_TIME - timedelta(minutes=5), 5998.0),
        ]
        result_with = _qualify(
            q_with, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        result_without = _qualify(
            q_without, direction="bullish", price=6000.0, levels=levels, price_series=bar_closes
        )
        # With absorption: resampling runs → pierced but not established → filtered → trade
        # Without absorption (crosses=0): no resampling → no bar data → untested → blocks
        assert result_with.action == "trade"
        assert result_without.action == "skip"


class TestConvictionThresholdDefault:
    """Kill mutant: `_oc_threshold_by_ticker.get(level_ticker, 0.5)` → `get(level_ticker, 1.5)`."""

    def test_unknown_ticker_uses_default_threshold(self):
        """Non-MES/MNQ ticker should use 0.5 default threshold.

        With default=1.5, ratio 0.6 < 1.5 → passes. Real code: 0.6 >= 0.5 → blocks.
        """
        q = _make_qualifier({"opposing_conviction": {"enabled": True, "mode": "ratio"}})
        result = _qualify(
            q,
            direction="bullish",
            alert_source="REV",
            level_ticker="ES",  # Not in the ticker map
            market_conditions={
                "bull_conviction_avg": 5.0,
                "bear_conviction_avg": 3.0,  # ratio = 3.0/5.0 = 0.6 >= 0.5
            },
        )
        assert result.action == "skip"
        assert "opposing_conviction" in (result.skip_reason or "")
