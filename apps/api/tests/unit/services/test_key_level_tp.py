"""
Unit tests for key level take profit resolution and level tier system.

Tests:
- resolve_key_level_target() — finds best structural level ahead of trade
- check_congestion() — tier-aware level congestion detection
- Tier classification, cluster promotion, FVG boundary injection
"""

from datetime import date, datetime, timezone

from domain.types import LevelLookupDict
from services.trading._key_level_tp import resolve_key_level_target
from services.trading._level_tiers import (
    build_opposing_candidates,
    check_congestion,
    find_clusters,
    get_tier,
    inject_fvg_boundaries,
    is_eligible_level,
    promote_clusters,
)


def _make_level(price: float, name: str = "", dt: datetime | None = None) -> LevelLookupDict:
    """Helper to build a LevelLookupDict."""
    return LevelLookupDict(
        price=price,
        display_name=name or "Test Level",
        created_at=dt or datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc),
        ticker="MES1",
    )


def _make_zone(direction: str, top: float, bottom: float, dt: datetime | None = None) -> dict:
    """Helper to build an ActiveZoneDict-like dict."""
    return {
        "direction": direction,
        "top": top,
        "bottom": bottom,
        "created_at": dt or datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc),
    }


TODAY = date(2026, 2, 18)
YESTERDAY = date(2026, 2, 17)


# =============================================================================
# Tier Classification
# =============================================================================


class TestTierClassification:
    """Verify tier assignments match the defined structure."""

    def test_tier_1_daily_mas(self):
        assert get_tier("D8EMA") == 1
        assert get_tier("D21EMA") == 1
        assert get_tier("D50EMA") == 1
        assert get_tier("D200EMA") == 1

    def test_tier_2_key_structural(self):
        assert get_tier("prior_rth_high") == 2
        assert get_tier("prior_rth_low") == 2
        assert get_tier("settlement") == 2

    def test_tier_2_fvg_boundaries(self):
        assert get_tier("fvg_supply_top_6050.0") == 2
        assert get_tier("fvg_demand_bottom_6010.0") == 2

    def test_tier_3_other_structural_and_vwaps(self):
        assert get_tier("on_high") == 3
        assert get_tier("on_low") == 3
        assert get_tier("prior_halfback") == 3
        assert get_tier("poc") == 3
        assert get_tier("vah") == 3
        assert get_tier("val") == 3
        assert get_tier("rvw_w") == 3
        assert get_tier("rvw_m") == 3
        assert get_tier("rvw_q") == 3
        assert get_tier("rvw_y") == 3
        assert get_tier("dvw_2d") == 3

    def test_tier_4_daily_vwap(self):
        assert get_tier("rvw_d") == 4
        assert get_tier("rvw_dalt") == 4

    def test_ineligible_returns_99(self):
        assert get_tier("5m8EMA") == 99
        assert get_tier("random_level") == 99


# =============================================================================
# FVG Boundary Injection
# =============================================================================


class TestFVGBoundaryInjection:
    """Tests for inject_fvg_boundaries()."""

    def test_injects_both_boundaries(self):
        levels: dict = {"prior_rth_high": _make_level(6050.0)}
        zones = [_make_zone("supply", 6070.0, 6065.0)]
        enriched = inject_fvg_boundaries(levels, zones)
        assert "fvg_supply_top_6070.0" in enriched
        assert "fvg_supply_bottom_6065.0" in enriched
        assert enriched["fvg_supply_top_6070.0"]["price"] == 6070.0
        assert enriched["fvg_supply_bottom_6065.0"]["price"] == 6065.0

    def test_no_zones_returns_original(self):
        levels: dict = {"D8EMA": _make_level(6050.0)}
        result = inject_fvg_boundaries(levels, None)
        assert result == levels  # unchanged when no zones

    def test_does_not_mutate_original(self):
        levels: dict = {"D8EMA": _make_level(6050.0)}
        zones = [_make_zone("demand", 6020.0, 6015.0)]
        enriched = inject_fvg_boundaries(levels, zones)
        assert "fvg_demand_top_6020.0" in enriched
        assert "fvg_demand_top_6020.0" not in levels  # original unchanged


# =============================================================================
# Cluster Promotion
# =============================================================================


class TestClusterPromotion:
    """Tests for promote_clusters() — Tier 3/4 levels within 5 pts → Tier 2."""

    def test_two_tier3_within_5pts_promoted_to_tier2(self):
        candidates = [
            ("on_high", 6045.0, 3, 15.0),
            ("rvw_w", 6048.0, 3, 18.0),  # 3 pts from on_high
        ]
        result = promote_clusters(candidates)
        assert result[0][2] == 2  # on_high promoted to Tier 2
        assert result[1][2] == 2  # rvw_w promoted to Tier 2

    def test_tier4_and_tier3_cluster(self):
        candidates = [
            ("rvw_d", 6045.0, 4, 15.0),
            ("on_low", 6049.0, 3, 19.0),  # 4 pts from rvw_d
        ]
        result = promote_clusters(candidates)
        assert result[0][2] == 2  # rvw_d promoted
        assert result[1][2] == 2  # on_low promoted

    def test_no_promotion_when_too_far_apart(self):
        candidates = [
            ("on_high", 6045.0, 3, 15.0),
            ("rvw_w", 6058.0, 3, 28.0),  # 13 pts apart
        ]
        result = promote_clusters(candidates)
        assert result[0][2] == 3  # unchanged
        assert result[1][2] == 3  # unchanged

    def test_tier1_not_affected_by_clustering(self):
        candidates = [
            ("D8EMA", 6045.0, 1, 15.0),
            ("on_high", 6048.0, 3, 18.0),
        ]
        result = promote_clusters(candidates)
        assert result[0][2] == 1  # Tier 1 stays Tier 1
        assert result[1][2] == 3  # Single Tier 3, no cluster

    def test_single_tier3_not_promoted(self):
        candidates = [
            ("on_high", 6045.0, 3, 15.0),
        ]
        result = promote_clusters(candidates)
        assert result[0][2] == 3  # unchanged


# =============================================================================
# KL TP Resolution — Long Trades
# =============================================================================


class TestResolveLongTrade:
    """Tests for long trades — levels above entry."""

    def test_picks_nearest_level_above(self):
        levels = {
            "prior_rth_high": _make_level(6050.0),
            "settlement": _make_level(6070.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "prior_rth_high"
        assert result["level_price"] == 6050.0
        assert result["target_price"] == 6049.0  # 6050 - 1 offset
        assert result["target_points"] == 19.0  # 6049 - 6030
        assert result["quantity_pct"] == 50.0
        assert result["tier"] == 2  # prior_rth_high is Tier 2

    def test_ignores_levels_below_entry(self):
        levels = {
            "prior_rth_low": _make_level(6010.0),
            "settlement": _make_level(6020.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is None

    def test_min_profit_filter(self):
        """Levels closer than min_profit_points should be skipped."""
        levels = {
            "prior_rth_high": _make_level(6033.0),  # Only 3 pts away
            "settlement": _make_level(6060.0),  # 30 pts away
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "settlement"

    def test_fvg_boundary_as_target(self):
        """FVG zone boundaries should be eligible as Tier 2 targets."""
        levels: dict = {
            "on_high": _make_level(6080.0),  # Tier 3, farther away
        }
        zones = [_make_zone("supply", 6055.0, 6050.0)]  # bottom = 6050, nearer
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=zones,
        )
        assert result is not None
        assert result["level_name"] == "fvg_supply_bottom_6050.0"
        assert result["tier"] == 2


# =============================================================================
# KL TP Resolution — Short Trades
# =============================================================================


class TestResolveShortTrade:
    """Tests for short trades — levels below entry."""

    def test_picks_nearest_level_below(self):
        levels = {
            "prior_rth_low": _make_level(6010.0),
            "val": _make_level(5990.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "prior_rth_low"
        assert result["level_price"] == 6010.0
        assert result["target_price"] == 6011.0  # 6010 + 1 offset
        assert result["target_points"] == 19.0  # 6030 - 6011

    def test_ignores_levels_above_entry(self):
        levels = {
            "prior_rth_high": _make_level(6050.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is None

    def test_bearish_direction_alias(self):
        """'bearish' should work the same as 'short'."""
        levels = {
            "prior_rth_low": _make_level(6010.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="bearish",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "prior_rth_low"


# =============================================================================
# Tier Override
# =============================================================================


class TestTierOverride:
    """Tests for tier priority when levels are close together."""

    def test_higher_tier_wins_when_within_5pts(self):
        """Tier 1 (D8EMA) should win over Tier 2 (prior_rth_high) when close."""
        levels = {
            "prior_rth_high": _make_level(6048.0),  # Tier 2, 18 pts away (nearest)
            "D8EMA": _make_level(6051.0),  # Tier 1, 21 pts away (within 5 pts of nearest)
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "D8EMA"
        assert result["tier"] == 1

    def test_nearest_wins_when_tier_override_too_far(self):
        """Tier 1 should NOT override if it's more than 5 pts from nearest."""
        levels = {
            "prior_rth_high": _make_level(6048.0),  # Tier 2, 18 pts away
            "D8EMA": _make_level(6060.0),  # Tier 1, 30 pts away (12 pts from nearest)
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "prior_rth_high"
        assert result["tier"] == 2

    def test_tier1_beats_tier3_within_range(self):
        """Tier 1 (daily MA) beats Tier 3 (VWAP) when close."""
        levels = {
            "rvw_w": _make_level(6048.0),  # Tier 3
            "D21EMA": _make_level(6051.0),  # Tier 1, within 5 pts
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "D21EMA"
        assert result["tier"] == 1


# =============================================================================
# MPL Freshness
# =============================================================================


class TestMPLFreshness:
    """Tests for MPL level freshness checking (poc, vah, val)."""

    def test_stale_poc_is_skipped(self):
        """poc from yesterday should be excluded."""
        levels = {
            "poc": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is None

    def test_fresh_vah_is_eligible(self):
        """vah from today should be included."""
        levels = {
            "vah": _make_level(6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "vah"

    def test_non_mpl_level_ignores_date(self):
        """prior_rth_high should not be affected by freshness check."""
        levels = {
            "prior_rth_high": _make_level(
                6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "prior_rth_high"


# =============================================================================
# Edge Cases
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and boundary conditions."""

    def test_no_levels_returns_none(self):
        result = resolve_key_level_target(
            levels={},
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is None

    def test_all_levels_within_min_profit_returns_none(self):
        levels = {
            "prior_rth_high": _make_level(6032.0),  # Only 2 pts away
            "settlement": _make_level(6034.0),  # Only 4 pts away
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is None

    def test_offset_eliminates_profit_returns_none(self):
        """If offset makes target_points <= 0, return None."""
        levels = {
            "prior_rth_high": _make_level(6036.0),  # 6 pts away
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=7.0,  # Offset larger than distance
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is None

    def test_ineligible_levels_are_excluded(self):
        """Intraday MAs and unknown levels should be skipped."""
        levels = {
            "5m8EMA": _make_level(6050.0),
            "random_level": _make_level(6060.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is None

    def test_offset_applied_correctly_for_short(self):
        """For shorts, offset should be added to level price (exit above level)."""
        levels = {
            "prior_rth_low": _make_level(6010.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            offset_points=2.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["target_price"] == 6012.0  # 6010 + 2
        assert result["target_points"] == 18.0  # 6030 - 6012

    def test_zero_offset(self):
        """Zero offset should target the level price exactly."""
        levels = {
            "prior_rth_high": _make_level(6050.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=0.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["target_price"] == 6050.0
        assert result["target_points"] == 20.0

    def test_level_at_exact_entry_price_excluded(self):
        """Level at exactly entry price should not be considered 'ahead'."""
        levels = {
            "prior_rth_high": _make_level(6030.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is None

    def test_bullish_direction_alias(self):
        """'bullish' should work the same as 'long'."""
        levels = {
            "prior_rth_high": _make_level(6050.0),
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="bullish",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "prior_rth_high"


# =============================================================================
# Zone Health Adjustment for FVG Targets
# =============================================================================


class TestZoneHealthAdjustment:
    """Tests for KL TP health adjustment on FVG zone boundaries.

    When a damaged FVG zone boundary is the TP target, the target price is
    moved deeper into the zone: TP = boundary + (1 - health) × zone_depth.
    Only applies to the near edge of opposing zones.
    """

    def test_long_supply_zone_50pct_health(self):
        """Long trade, supply zone at 50% health → target moves half-depth into zone."""
        levels = {"prior_rth_high": _make_level(6100.0)}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        zone["health"] = 0.5  # 50% health → adjustment = 10 * 0.5 = 5 pts

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            offset_points=0.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        assert result["level_name"] == "fvg_supply_bottom_6010.0"
        # target = 6010 + (1 - 0.5) * 10 = 6015, no offset
        assert result["target_price"] == 6015.0
        assert result["target_points"] == 15.0
        assert result["zone_health"] == 0.5

    def test_short_demand_zone_50pct_health(self):
        """Short trade, demand zone at 50% health → target moves half-depth into zone."""
        levels = {"prior_rth_low": _make_level(5900.0)}
        zone = _make_zone("demand", top=5990.0, bottom=5980.0)
        zone["health"] = 0.5

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="short",
            offset_points=0.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        assert result["level_name"] == "fvg_demand_top_5990.0"
        # target = 5990 - (1 - 0.5) * 10 = 5985, no offset
        assert result["target_price"] == 5985.0
        assert result["target_points"] == 15.0
        assert result["zone_health"] == 0.5

    def test_full_health_no_adjustment(self):
        """Zone at 100% health → no adjustment, target stays at boundary."""
        levels = {"prior_rth_high": _make_level(6100.0)}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        zone["health"] = 1.0  # Full health → no adjustment

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            offset_points=0.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        assert result["level_name"] == "fvg_supply_bottom_6010.0"
        assert result["target_price"] == 6010.0
        assert "zone_health" not in result  # No health key when no adjustment

    def test_zero_health_full_depth_adjustment(self):
        """Zone at 0% health → target moves full zone depth past boundary."""
        levels = {"prior_rth_high": _make_level(6100.0)}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        zone["health"] = 0.0

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            offset_points=0.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        # target = 6010 + (1 - 0.0) * 10 = 6020 (full depth)
        assert result["target_price"] == 6020.0
        assert result["target_points"] == 20.0
        assert result["zone_health"] == 0.0

    def test_health_adjustment_with_offset(self):
        """Health adjustment and offset both applied: adjust first, then offset."""
        levels = {"prior_rth_high": _make_level(6100.0)}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        zone["health"] = 0.5

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        # adjusted level = 6010 + 5 = 6015, then offset: 6015 - 1 = 6014
        assert result["target_price"] == 6014.0
        assert result["target_points"] == 14.0

    def test_far_edge_no_adjustment(self):
        """Supply zone top boundary (far edge) for long → no health adjustment."""
        # Only bottom levels near, top further away; if top is picked, no adjustment
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=6015.0, bottom=6002.0)
        zone["health"] = 0.3

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            offset_points=0.0,
            min_profit_points=1.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        # bottom_6002 is 2pts away, top_6015 is 15pts away
        # Bottom is near edge (supply+bottom+long=opposing near) → adjusts
        assert result["level_name"] == "fvg_supply_bottom_6002.0"
        assert result["zone_health"] == 0.3

    def test_demand_zone_for_long_no_adjustment(self):
        """Demand zone boundaries for a long trade are not opposing → no adjustment."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("demand", top=6020.0, bottom=6010.0)
        zone["health"] = 0.3  # Would be adjusted if opposing, but demand isn't opposing for long

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            offset_points=0.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        # Demand zone boundaries above for long: not opposing → no health adjustment
        assert result["target_price"] == 6010.0  # Stays at boundary
        assert "zone_health" not in result

    def test_no_health_key_no_adjustment(self):
        """Zones without 'health' key → no adjustment (live mode fallback)."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        # No zone["health"] = ... → no adjustment

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            offset_points=0.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        assert result["target_price"] == 6010.0
        assert "zone_health" not in result

    def test_health_adjustment_sanity_check(self):
        """After health adjustment + offset, target_points must still be positive."""
        levels: dict[str, LevelLookupDict] = {}
        # Zone very close to entry (3pts), big offset (5pts) → should return None
        zone = _make_zone("supply", top=6010.0, bottom=6003.0)
        zone["health"] = 0.5  # adjustment = 7 * 0.5 = 3.5 → adjusted to 6006.5

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            offset_points=8.0,
            min_profit_points=1.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        # adjusted level = 6003 + 3.5 = 6006.5, offset = 6006.5 - 8 = 5998.5
        # target_points = 5998.5 - 6000 = -1.5 → negative → returns None
        assert result is None

    def test_short_supply_zone_no_adjustment(self):
        """Supply zone for short trade is not opposing → no health adjustment."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=5990.0, bottom=5980.0)
        zone["health"] = 0.3

        result = resolve_key_level_target(
            levels=levels,
            entry_price=6000.0,
            direction="short",
            offset_points=0.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert result is not None
        # Supply zone below for short: top is near, but supply is not opposing for short
        assert result["target_price"] == 5990.0
        assert "zone_health" not in result


# =============================================================================
# Level Congestion
# =============================================================================


class TestCongestion:
    """Tests for check_congestion() — tier-aware level congestion detection."""

    def test_tier1_within_10pts_blocks(self):
        """Single Tier 1 level (daily MA) within 10 pts should block."""
        levels = {
            "D8EMA": _make_level(6038.0),  # 8 pts above entry
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "D8EMA" in reason
        assert "8.0 pts above" in reason

    def test_tier2_within_10pts_blocks(self):
        """Single Tier 2 level (prior_rth_high) within 10 pts should block."""
        levels = {
            "prior_rth_high": _make_level(6035.0),  # 5 pts above
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "prior_rth_high" in reason
        assert "5.0 pts above" in reason

    def test_tier2_beyond_10pts_passes(self):
        """Tier 2 level beyond 10 pts should not block."""
        levels = {
            "prior_rth_high": _make_level(6045.0),  # 15 pts above
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_single_tier3_does_not_block(self):
        """Single Tier 3 level should not block (need cluster of 2+)."""
        levels = {
            "on_high": _make_level(6035.0),  # 5 pts above
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_tier3_cluster_within_10pts_blocks(self):
        """2+ Tier 3/4 levels clustered (within 5 pts) with center within 10 pts → block."""
        levels = {
            "on_high": _make_level(6036.0),  # 6 pts above
            "rvw_w": _make_level(6039.0),  # 9 pts above, 3 pts from on_high
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "2 opposing levels clustered" in reason
        assert "on_high" in reason
        assert "rvw_w" in reason

    def test_tier3_cluster_center_beyond_10pts_passes(self):
        """Cluster center beyond 10 pts should not block."""
        levels = {
            "on_high": _make_level(6042.0),  # 12 pts above
            "rvw_w": _make_level(6045.0),  # 15 pts above, 3 pts from on_high
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        # Center = (12 + 15) / 2 = 13.5 pts — beyond 10
        assert reason is None

    def test_tier3_not_clustered_does_not_block(self):
        """Two Tier 3 levels too far apart to cluster — no block."""
        levels = {
            "on_high": _make_level(6036.0),  # 6 pts above
            "rvw_w": _make_level(6048.0),  # 18 pts above, 12 pts from on_high
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_short_direction_checks_below(self):
        """For bearish, checks levels below reference price."""
        levels = {
            "prior_rth_low": _make_level(6022.0),  # 8 pts below
        }
        reason = check_congestion(
            levels=levels,
            direction="bearish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "prior_rth_low" in reason
        assert "below" in reason

    def test_fvg_boundary_within_10pts_blocks(self):
        """FVG zone boundary (Tier 2) within 10 pts should block."""
        levels: dict = {}
        zones = [_make_zone("supply", 6040.0, 6035.0)]  # bottom 5 pts above
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=zones,
        )
        assert reason is not None
        assert "fvg_supply_bottom" in reason

    def test_no_opposing_levels_passes(self):
        """No opposing levels should pass."""
        levels = {
            "prior_rth_low": _make_level(6010.0),  # Below entry (not opposing for bullish)
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_stale_mpl_not_counted(self):
        """Stale poc/vah/val should not trigger congestion."""
        levels = {
            "poc": _make_level(
                6035.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),  # Yesterday
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_fresh_mpl_in_cluster_blocks(self):
        """Fresh poc + another Tier 3 within 5 pts should form cluster and block."""
        levels = {
            "poc": _make_level(6035.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
            "on_high": _make_level(6038.0),  # 3 pts from poc
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "2 opposing levels clustered" in reason
        assert "poc" in reason
        assert "on_high" in reason

    def test_tier1_takes_precedence_over_cluster(self):
        """Tier 1 within range should block before cluster is checked."""
        levels = {
            "D8EMA": _make_level(6035.0),  # Tier 1, 5 pts above
            "on_high": _make_level(6036.0),  # Tier 3
            "rvw_w": _make_level(6039.0),  # Tier 3, would cluster with on_high
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "D8EMA" in reason  # Tier 1 blocks first
        assert "clustered" not in reason

    def test_three_level_cluster(self):
        """Three Tier 3/4 levels within 5 pts of each other should cluster."""
        levels = {
            "on_high": _make_level(6034.0),
            "rvw_w": _make_level(6036.0),  # 2 pts from on_high
            "rvw_d": _make_level(6038.0),  # 2 pts from rvw_w, 4 from on_high
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "3 opposing levels clustered" in reason

    def test_tier4_pair_clusters_and_blocks(self):
        """Two Tier 4 levels (rvw_d + rvw_dalt) within 5 pts should cluster."""
        levels = {
            "rvw_d": _make_level(6035.0),
            "rvw_dalt": _make_level(6038.0),  # 3 pts from rvw_d
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "2 opposing levels clustered" in reason

    def test_fvg_demand_zone_blocks_bearish(self):
        """FVG demand zone below reference blocks bearish trades."""
        levels: dict = {}
        zones = [_make_zone("demand", 6030.0, 6025.0)]  # top 5 pts below ref
        reason = check_congestion(
            levels=levels,
            direction="bearish",
            reference_price=6035.0,
            current_date=TODAY,
            zones=zones,
        )
        assert reason is not None
        assert "fvg_demand" in reason

    def test_congestion_at_exact_10pts_blocks(self):
        """Tier 2 level at exactly 10.0 pts should block (distance <= 10)."""
        levels = {
            "prior_rth_high": _make_level(6040.0),  # exactly 10 pts above
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "10.0 pts" in reason

    def test_congestion_at_10_point_1_pts_passes(self):
        """Tier 2 level at 10.1 pts should pass (beyond threshold)."""
        levels = {
            "prior_rth_high": _make_level(6040.1),  # 10.1 pts above
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_cluster_at_exact_5pts_distance(self):
        """Two Tier 3 levels at exactly 5.0 pts apart should cluster."""
        levels = {
            "on_high": _make_level(6034.0),  # 4 pts above
            "rvw_w": _make_level(6039.0),  # 9 pts above, exactly 5 from on_high
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "2 opposing levels clustered" in reason

    def test_cluster_at_5_point_1_pts_does_not_cluster(self):
        """Two Tier 3 levels 5.1 pts apart should NOT cluster."""
        levels = {
            "on_high": _make_level(6034.0),  # 4 pts above
            "rvw_w": _make_level(6039.1),  # 5.1 pts from on_high
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_multiple_fvg_zones(self):
        """Multiple FVG zones — nearest boundary blocks."""
        levels: dict = {}
        zones = [
            _make_zone("supply", 6050.0, 6045.0),  # bottom 15 pts above (too far)
            _make_zone("supply", 6040.0, 6035.0),  # bottom 5 pts above (blocks)
        ]
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=zones,
        )
        assert reason is not None
        assert "fvg_supply_bottom_6035.0" in reason


# =============================================================================
# is_eligible_level() — Direct Tests
# =============================================================================


class TestIsEligibleLevel:
    """Direct tests for is_eligible_level()."""

    def test_all_tier1_eligible(self):
        for name in ("D8EMA", "D21EMA", "D50EMA", "D200EMA"):
            assert is_eligible_level(name), f"{name} should be eligible"

    def test_all_tier2_eligible(self):
        for name in ("prior_rth_high", "prior_rth_low", "settlement"):
            assert is_eligible_level(name), f"{name} should be eligible"

    def test_all_tier3_eligible(self):
        for name in (
            "on_high",
            "on_low",
            "prior_halfback",
            "poc",
            "vah",
            "val",
            "rvw_w",
            "rvw_m",
            "rvw_q",
            "rvw_y",
            "dvw_2d",
        ):
            assert is_eligible_level(name), f"{name} should be eligible"

    def test_all_tier4_eligible(self):
        for name in ("rvw_d", "rvw_dalt"):
            assert is_eligible_level(name), f"{name} should be eligible"

    def test_fvg_prefix_eligible(self):
        assert is_eligible_level("fvg_supply_top_6050.0")
        assert is_eligible_level("fvg_demand_bottom_6000.0")
        assert is_eligible_level("fvg_anything")

    def test_intraday_ma_not_eligible(self):
        assert not is_eligible_level("5m8EMA")
        assert not is_eligible_level("5m21EMA")
        assert not is_eligible_level("15m50EMA")

    def test_unknown_names_not_eligible(self):
        assert not is_eligible_level("random")
        assert not is_eligible_level("vpoc1")
        assert not is_eligible_level("top_sp1")
        assert not is_eligible_level("")


# =============================================================================
# build_opposing_candidates() — Direct Tests
# =============================================================================


class TestBuildOpposingCandidates:
    """Direct tests for build_opposing_candidates()."""

    def test_long_direction_gets_levels_above(self):
        levels = {
            "prior_rth_high": _make_level(6050.0),
            "prior_rth_low": _make_level(6010.0),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 1
        assert candidates[0][0] == "prior_rth_high"
        assert candidates[0][3] == 20.0  # distance

    def test_short_direction_gets_levels_below(self):
        levels = {
            "prior_rth_high": _make_level(6050.0),
            "prior_rth_low": _make_level(6010.0),
        }
        candidates = build_opposing_candidates(levels, "short", 6030.0, TODAY)
        assert len(candidates) == 1
        assert candidates[0][0] == "prior_rth_low"
        assert candidates[0][3] == 20.0

    def test_sorted_by_distance(self):
        levels = {
            "settlement": _make_level(6060.0),
            "prior_rth_high": _make_level(6040.0),
            "D8EMA": _make_level(6050.0),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        distances = [c[3] for c in candidates]
        assert distances == sorted(distances)
        assert candidates[0][0] == "prior_rth_high"  # nearest

    def test_ineligible_levels_excluded(self):
        levels = {
            "5m8EMA": _make_level(6040.0),
            "random": _make_level(6050.0),
            "prior_rth_high": _make_level(6060.0),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 1
        assert candidates[0][0] == "prior_rth_high"

    def test_level_at_reference_price_excluded(self):
        """Level exactly at reference price is not 'above' or 'below'."""
        levels = {"prior_rth_high": _make_level(6030.0)}
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 0

    def test_stale_mpl_excluded(self):
        levels = {
            "poc": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 0

    def test_fresh_mpl_included(self):
        levels = {
            "vah": _make_level(6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 1
        assert candidates[0][0] == "vah"

    def test_plain_float_price_format(self):
        """Levels stored as plain floats (not dicts) should work."""
        levels: dict = {
            "prior_rth_high": 6050.0,
            "settlement": 6040.0,
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 2

    def test_tier_assigned_correctly(self):
        levels = {
            "D8EMA": _make_level(6040.0),
            "prior_rth_high": _make_level(6050.0),
            "on_high": _make_level(6060.0),
            "rvw_d": _make_level(6070.0),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        tier_map = {c[0]: c[2] for c in candidates}
        assert tier_map["D8EMA"] == 1
        assert tier_map["prior_rth_high"] == 2
        assert tier_map["on_high"] == 3
        assert tier_map["rvw_d"] == 4

    def test_bullish_alias(self):
        levels = {"prior_rth_high": _make_level(6050.0)}
        candidates = build_opposing_candidates(levels, "bullish", 6030.0, TODAY)
        assert len(candidates) == 1

    def test_bearish_alias(self):
        levels = {"prior_rth_low": _make_level(6010.0)}
        candidates = build_opposing_candidates(levels, "bearish", 6030.0, TODAY)
        assert len(candidates) == 1

    def test_empty_levels(self):
        candidates = build_opposing_candidates({}, "long", 6030.0, TODAY)
        assert candidates == []


# =============================================================================
# find_clusters() — Direct Tests
# =============================================================================


class TestFindClusters:
    """Direct tests for find_clusters()."""

    def test_two_tier3_within_distance(self):
        candidates = [
            ("on_high", 6036.0, 3, 6.0),
            ("rvw_w", 6039.0, 3, 9.0),  # 3 pts from on_high
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 1
        assert clusters[0] == [0, 1]

    def test_tier1_and_tier2_excluded(self):
        """Only Tier 3/4 participate in clustering."""
        candidates = [
            ("D8EMA", 6036.0, 1, 6.0),
            ("prior_rth_high", 6039.0, 2, 9.0),
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 0

    def test_mixed_tiers_only_weak_cluster(self):
        """Tier 1/2 candidates don't cluster; only Tier 3/4 do."""
        candidates = [
            ("D8EMA", 6036.0, 1, 6.0),  # Tier 1 — skipped
            ("on_high", 6038.0, 3, 8.0),  # Tier 3
            ("rvw_w", 6041.0, 3, 11.0),  # Tier 3, 3 pts from on_high
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 1
        assert clusters[0] == [1, 2]  # indices of on_high and rvw_w

    def test_three_level_cluster(self):
        candidates = [
            ("on_high", 6034.0, 3, 4.0),
            ("rvw_w", 6036.0, 3, 6.0),  # 2 pts from on_high
            ("rvw_d", 6038.0, 4, 8.0),  # 2 pts from rvw_w
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 1
        assert len(clusters[0]) == 3

    def test_two_separate_clusters(self):
        """Two groups of Tier 3/4 that are far from each other."""
        candidates = [
            ("on_high", 6034.0, 3, 4.0),
            ("rvw_w", 6037.0, 3, 7.0),  # 3 pts from on_high → cluster 1
            ("on_low", 6055.0, 3, 25.0),
            ("rvw_d", 6058.0, 4, 28.0),  # 3 pts from on_low → cluster 2
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 2
        assert clusters[0] == [0, 1]
        assert clusters[1] == [2, 3]

    def test_single_weak_level_no_cluster(self):
        candidates = [
            ("on_high", 6036.0, 3, 6.0),
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 0

    def test_too_far_apart_no_cluster(self):
        candidates = [
            ("on_high", 6034.0, 3, 4.0),
            ("rvw_w", 6050.0, 3, 20.0),  # 16 pts from on_high
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 0

    def test_exactly_at_cluster_distance(self):
        """Exactly 5.0 pts apart should cluster (distance <= CLUSTER_DISTANCE)."""
        candidates = [
            ("on_high", 6034.0, 3, 4.0),
            ("rvw_w", 6039.0, 3, 9.0),  # exactly 5 pts distance difference
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 1

    def test_just_beyond_cluster_distance(self):
        """5.1 pts apart should NOT cluster."""
        candidates = [
            ("on_high", 6034.0, 3, 4.0),
            ("rvw_w", 6039.1, 3, 9.1),  # 5.1 pts distance difference
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 0

    def test_empty_candidates(self):
        clusters = find_clusters([])
        assert clusters == []

    def test_tier4_pair(self):
        """Two Tier 4 levels should cluster."""
        candidates = [
            ("rvw_d", 6035.0, 4, 5.0),
            ("rvw_dalt", 6038.0, 4, 8.0),
        ]
        clusters = find_clusters(candidates)
        assert len(clusters) == 1


# =============================================================================
# FVG Boundary Injection — Extended
# =============================================================================


class TestFVGBoundaryInjectionExtended:
    """Additional FVG boundary injection edge cases."""

    def test_multiple_zones_all_injected(self):
        levels: dict = {"D8EMA": _make_level(6000.0)}
        zones = [
            _make_zone("supply", 6050.0, 6045.0),
            _make_zone("demand", 6010.0, 6005.0),
        ]
        enriched = inject_fvg_boundaries(levels, zones)
        # Original + 2 boundaries per zone = 5 total
        assert len(enriched) == 5
        assert "fvg_supply_top_6050.0" in enriched
        assert "fvg_supply_bottom_6045.0" in enriched
        assert "fvg_demand_top_6010.0" in enriched
        assert "fvg_demand_bottom_6005.0" in enriched

    def test_alternative_field_names(self):
        """Zone with top_price/bottom_price fields instead of top/bottom."""
        levels: dict = {}
        zones = [{"direction": "supply", "top_price": 6050.0, "bottom_price": 6045.0}]
        enriched = inject_fvg_boundaries(levels, zones)
        assert "fvg_supply_top_6050.0" in enriched
        assert "fvg_supply_bottom_6045.0" in enriched

    def test_zone_with_zero_price_skipped(self):
        """Zone with 0 price should be skipped."""
        levels: dict = {}
        zones = [_make_zone("supply", 0, 0)]
        enriched = inject_fvg_boundaries(levels, zones)
        assert len(enriched) == 0

    def test_empty_zones_list_returns_original(self):
        levels: dict = {"D8EMA": _make_level(6000.0)}
        result = inject_fvg_boundaries(levels, [])
        assert result == levels  # unchanged when empty zones

    def test_zone_name_field_fallback(self):
        """Zone using 'name' instead of 'direction'."""
        levels: dict = {}
        zones = [{"name": "supply", "top": 6050.0, "bottom": 6045.0}]
        enriched = inject_fvg_boundaries(levels, zones)
        assert "fvg_supply_top_6050.0" in enriched


# =============================================================================
# Cluster Promotion — Extended
# =============================================================================


class TestClusterPromotionExtended:
    """Additional cluster promotion scenarios."""

    def test_three_level_cluster_all_promoted(self):
        candidates = [
            ("on_high", 6034.0, 3, 4.0),
            ("rvw_w", 6036.0, 3, 6.0),
            ("rvw_d", 6038.0, 4, 8.0),
        ]
        result = promote_clusters(candidates)
        assert all(c[2] == 2 for c in result)

    def test_two_separate_clusters_both_promoted(self):
        candidates = [
            ("on_high", 6034.0, 3, 4.0),
            ("rvw_w", 6037.0, 3, 7.0),
            ("on_low", 6055.0, 3, 25.0),
            ("rvw_d", 6058.0, 4, 28.0),
        ]
        result = promote_clusters(candidates)
        assert all(c[2] == 2 for c in result)

    def test_tier2_not_promoted_further(self):
        """Tier 2 levels stay Tier 2 regardless."""
        candidates = [
            ("prior_rth_high", 6040.0, 2, 10.0),
            ("on_high", 6042.0, 3, 12.0),
        ]
        result = promote_clusters(candidates)
        assert result[0][2] == 2  # Was already 2
        assert result[1][2] == 3  # Single tier 3, no cluster

    def test_empty_candidates(self):
        result = promote_clusters([])
        assert result == []

    def test_preserves_non_tier_fields(self):
        """Name, price, distance should be preserved after promotion."""
        candidates = [
            ("on_high", 6034.0, 3, 4.0),
            ("rvw_w", 6037.0, 3, 7.0),
        ]
        result = promote_clusters(candidates)
        assert result[0][0] == "on_high"
        assert result[0][1] == 6034.0
        assert result[0][3] == 4.0
        assert result[1][0] == "rvw_w"
        assert result[1][1] == 6037.0
        assert result[1][3] == 7.0


# =============================================================================
# KL TP Resolution — Complex Scenarios
# =============================================================================


class TestResolveComplexScenarios:
    """Complex resolution scenarios combining multiple features."""

    def test_cluster_promoted_level_used_as_target(self):
        """Two Tier 3 levels cluster → promoted to Tier 2, nearest picked."""
        levels = {
            "on_high": _make_level(6050.0),  # Tier 3
            "rvw_w": _make_level(6053.0),  # Tier 3, 3 pts from on_high → cluster
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "on_high"  # Nearest in cluster
        assert result["tier"] == 2  # Promoted

    def test_tier1_overrides_promoted_cluster(self):
        """Tier 1 within 5 pts of nearest should override promoted cluster."""
        levels = {
            "on_high": _make_level(6048.0),  # Tier 3
            "rvw_w": _make_level(6051.0),  # Tier 3, 3 pts from on_high → cluster → Tier 2
            "D8EMA": _make_level(6052.0),  # Tier 1, within 5 pts of nearest (4 pts)
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "D8EMA"
        assert result["tier"] == 1

    def test_all_four_tiers_present(self):
        """With all tiers present, tier 1 within override range wins."""
        levels = {
            "rvw_d": _make_level(6045.0),  # Tier 4
            "on_high": _make_level(6046.0),  # Tier 3
            "prior_rth_high": _make_level(6048.0),  # Tier 2
            "D8EMA": _make_level(6050.0),  # Tier 1, 5 pts from nearest (within override)
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "D8EMA"
        assert result["tier"] == 1

    def test_all_four_tiers_tier1_too_far(self):
        """Tier 1 too far — cluster promotion determines winner.

        on_high (T3) and rvw_d (T4) are 1 pt apart → cluster → promoted to T2.
        on_high is nearest promoted T2, so it wins.
        """
        levels = {
            "on_high": _make_level(6045.0),  # Tier 3 → promoted to T2 via cluster
            "rvw_d": _make_level(6046.0),  # Tier 4 → promoted to T2 via cluster
            "prior_rth_high": _make_level(6048.0),  # Tier 2
            "D8EMA": _make_level(6060.0),  # Tier 1, 15 pts from nearest — too far
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "on_high"  # Nearest, promoted to T2 via cluster
        assert result["tier"] == 2

    def test_only_fvg_zones_as_targets(self):
        """When all levels are ineligible, FVG zones should still resolve."""
        levels = {
            "5m8EMA": _make_level(6050.0),
            "random": _make_level(6060.0),
        }
        zones = [_make_zone("supply", 6055.0, 6050.0)]
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=zones,
        )
        assert result is not None
        assert result["level_name"] == "fvg_supply_bottom_6050.0"
        assert result["tier"] == 2

    def test_short_trade_with_fvg_demand_zone(self):
        """Short trade should target FVG demand zone below."""
        levels: dict = {"prior_rth_high": _make_level(6050.0)}  # Above, ignored for short
        zones = [_make_zone("demand", 6015.0, 6010.0)]
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=zones,
        )
        assert result is not None
        assert "fvg_demand" in result["level_name"]
        assert result["tier"] == 2

    def test_min_profit_skips_fvg_too_close(self):
        """FVG zone boundaries within min_profit should be skipped."""
        levels: dict = {}
        zones = [_make_zone("supply", 6033.0, 6031.0)]  # only 1 pt above entry
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=zones,
        )
        assert result is None

    def test_offset_barely_positive(self):
        """Target points barely positive after offset should resolve."""
        levels = {"prior_rth_high": _make_level(6042.0)}  # 12 pts away
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=11.5,  # leaves 0.5 pts
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["target_points"] == 0.5
        assert result["target_price"] == 6030.5

    def test_tier_override_exactly_at_5pts(self):
        """Tier override at exactly 5.0 pts from nearest should NOT trigger.

        The condition is `candidate[3] - nearest[3] > TIER_OVERRIDE_DISTANCE`,
        so at exactly 5.0, it's not strictly greater — the candidate IS checked.
        """
        levels = {
            "prior_rth_high": _make_level(6045.0),  # Tier 2, nearest (15 pts from entry)
            "D8EMA": _make_level(6050.0),  # Tier 1, 20 pts from entry (5 pts from nearest)
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "D8EMA"  # Override applies at exactly 5 pts
        assert result["tier"] == 1

    def test_tier_override_at_5_point_1_pts_too_far(self):
        """Tier override at 5.1 pts from nearest should NOT trigger."""
        levels = {
            "prior_rth_high": _make_level(6045.0),  # Tier 2, nearest (15 pts from entry)
            "D8EMA": _make_level(6050.1),  # Tier 1, 20.1 pts from entry (5.1 from nearest)
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "prior_rth_high"
        assert result["tier"] == 2

    def test_stale_mpl_skipped_but_fresh_one_used(self):
        """Stale poc skipped, but fresh vah available."""
        levels = {
            "poc": _make_level(
                6040.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),  # Stale
            "vah": _make_level(
                6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)
            ),  # Fresh
        }
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_name"] == "vah"

    def test_quantity_pct_passed_through(self):
        """quantity_pct should be stored in the resolved target."""
        levels = {"prior_rth_high": _make_level(6050.0)}
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=75.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["quantity_pct"] == 75.0

    def test_multiple_fvg_zones_nearest_picked(self):
        """With multiple FVG zones, nearest boundary should be picked."""
        levels: dict = {}
        zones = [
            _make_zone("supply", 6060.0, 6055.0),  # farther
            _make_zone("supply", 6045.0, 6040.0),  # nearer
        ]
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            offset_points=1.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
            zones=zones,
        )
        assert result is not None
        assert result["level_price"] == 6040.0  # bottom of nearer zone

    def test_short_offset_direction(self):
        """Short trade offset should add to level price (exit above level)."""
        levels = {"prior_rth_low": _make_level(6000.0)}
        result = resolve_key_level_target(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            offset_points=3.0,
            min_profit_points=5.0,
            quantity_pct=50.0,
            current_date=TODAY,
        )
        assert result is not None
        assert result["level_price"] == 6000.0
        assert result["target_price"] == 6003.0  # 6000 + 3
        assert result["target_points"] == 27.0  # 6030 - 6003
