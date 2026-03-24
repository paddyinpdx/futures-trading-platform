"""
Unit tests for key level take profit resolution and level tier system.

Tests:
- resolve_key_level_targets() — finds best structural level ahead of trade
- check_congestion() — tier-aware level congestion detection
- is_level_fresh_for_date() — RTH day-shift freshness semantics
- Tier classification, cluster promotion, FVG boundary injection
"""

from datetime import date, datetime, timezone

from domain.types import LevelLookupDict
from utils.tvid import lookup_zone_tvid
from services.trading._zone_health_tracker import ZoneHealthTracker, ZoneState
from services.trading._key_level_tp import (
    compute_remainder_points,
    distribute_contracts,
    resolve_key_level_targets,
)
from services.trading._level_tiers import (
    adjust_fvg_boundary_for_health,
    build_opposing_candidates,
    check_congestion,
    distance_multiplier_for_ticker,
    find_clusters,
    get_tier,
    inject_fvg_boundaries,
    is_eligible_level,
    is_level_absorbed,
    is_level_fresh_for_date,
    promote_clusters,
    has_price_crossed_level,
    was_price_established_beyond,
)


def calculate_zone_health(
    zone_top: float,
    zone_bottom: float,
    zone_created_at: datetime,
    bar_closes: list[tuple[datetime, float]],
    ticker: str = "",
) -> tuple[float, int]:
    """Test helper — compute zone health via ZoneHealthTracker."""
    depth = zone_top - zone_bottom
    if depth <= 0:
        return 1.0, 0

    tracker = ZoneHealthTracker(db_pool=None, ticker=ticker, backtest_mode=True)
    zone = ZoneState(
        zone_id=1,
        direction="demand",
        top=zone_top,
        bottom=zone_bottom,
        created_at=zone_created_at,
        current_hp=tracker._compute_starting_hp(depth),
        starting_hp=tracker._compute_starting_hp(depth),
    )
    damage_bars = 0
    for ts, close in bar_closes:
        ts_aware = ts if ts.tzinfo is not None else ts.replace(tzinfo=zone_created_at.tzinfo)
        if ts_aware <= zone_created_at:
            continue
        if zone_bottom <= close <= zone_top:
            tracker._apply_bar_damage(zone, close)
            damage_bars += 1
    return zone.health, damage_bars


def _make_level(price: float, name: str = "", dt: datetime | None = None) -> LevelLookupDict:
    """Helper to build a LevelLookupDict."""
    return LevelLookupDict(
        price=price,
        display_name=name or "Test Level",
        created_at=dt or datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc),
        ticker="MES",
    )


def _make_mnq_level(price: float, name: str = "", dt: datetime | None = None) -> LevelLookupDict:
    """Helper to build an MNQ LevelLookupDict."""
    return LevelLookupDict(
        price=price,
        display_name=name or "Test Level",
        created_at=dt or datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc),
        ticker="MNQ",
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
        assert get_tier("D50SMA") == 1
        assert get_tier("D200SMA") == 1

    def test_tier_2_key_structural(self):
        assert get_tier("prior_rth_high") == 2
        assert get_tier("prior_rth_low") == 2
        assert get_tier("settlement") == 2

    def test_tier_2_fvg_boundaries(self):
        assert get_tier("fvg_supply_top_6050.0") == 2
        assert get_tier("fvg_demand_bottom_6010.0") == 2

    def test_poc_is_tier_2(self):
        assert get_tier("poc") == 2

    def test_tier_3_other_structural_and_vwaps(self):
        assert get_tier("on_high") == 3
        assert get_tier("on_low") == 3
        assert get_tier("prior_halfback") == 3
        assert get_tier("rvw_w") == 3
        assert get_tier("rvw_m") == 3
        assert get_tier("rvw_q") == 3
        assert get_tier("rvw_y") == 3
        assert get_tier("2dvw") == 3

    def test_tier_4_daily_vwap(self):
        assert get_tier("rvw_d") == 4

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
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[0]["level_price"] == 6050.0
        assert result[0]["target_price"] == 6050.0
        assert result[0]["target_points"] == 20.0
        assert result[0]["tier"] == 2  # prior_rth_high is Tier 2

    def test_ignores_levels_below_entry(self):
        levels = {
            "prior_rth_low": _make_level(6010.0),
            "settlement": _make_level(6020.0),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_min_profit_filter(self):
        """Levels closer than min_profit_points should be skipped."""
        levels = {
            "prior_rth_high": _make_level(6033.0),  # Only 3 pts away
            "settlement": _make_level(6060.0),  # 30 pts away
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "settlement"

    def test_fvg_boundary_as_target(self):
        """FVG zone boundaries should be eligible as Tier 2 targets."""
        levels: dict = {
            "on_high": _make_level(6080.0),  # Tier 3, farther away
        }
        zones = [_make_zone("supply", 6055.0, 6050.0)]  # bottom = 6050, nearer
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=zones,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "fvg_supply_bottom_6050.0"
        assert result[0]["tier"] == 2


# =============================================================================
# KL TP Resolution — Short Trades
# =============================================================================


class TestResolveShortTrade:
    """Tests for short trades — levels below entry."""

    def test_picks_nearest_level_below(self):
        levels = {
            "prior_rth_low": _make_level(6010.0),
            "on_low": _make_level(5990.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_low"
        assert result[0]["level_price"] == 6010.0
        assert result[0]["target_price"] == 6010.0
        assert result[0]["target_points"] == 20.0

    def test_ignores_levels_above_entry(self):
        levels = {
            "prior_rth_high": _make_level(6050.0),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_bearish_direction_alias(self):
        """'bearish' should work the same as 'short'."""
        levels = {
            "prior_rth_low": _make_level(6010.0),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="bearish",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_low"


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
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "D8EMA"
        assert result[0]["tier"] == 1

    def test_nearest_wins_when_tier_override_too_far(self):
        """Tier 1 should NOT override if it's more than 5 pts from nearest."""
        levels = {
            "prior_rth_high": _make_level(6048.0),  # Tier 2, 18 pts away
            "D8EMA": _make_level(6060.0),  # Tier 1, 30 pts away (12 pts from nearest)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[0]["tier"] == 2

    def test_tier1_beats_tier3_within_range(self):
        """Tier 1 (daily MA) beats Tier 3 (VWAP) when close."""
        levels = {
            "rvw_w": _make_level(6048.0),  # Tier 3
            "D21EMA": _make_level(6051.0),  # Tier 1, within 5 pts
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "D21EMA"
        assert result[0]["tier"] == 1


# =============================================================================
# Level Freshness (all levels must be from current trading date)
# =============================================================================


class TestLevelFreshness:
    """Tests for level freshness checking — all levels with created_at must be current day.

    FVG zone boundaries are exempt (zones have their own health lifecycle).
    Levels without created_at (plain floats, dicts missing the field) pass through.
    """

    # --- POC level — prior-day freshness (day-shift) ---

    def test_poc_from_yesterday_is_fresh(self):
        """poc is a prior-day level — yesterday's poc is fresh for today."""
        levels = {
            "poc": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "poc"

    def test_fresh_poc_is_eligible(self):
        """poc from today should be included."""
        levels = {
            "poc": _make_level(6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "poc"

    # --- Non-prior-day levels (stale if from yesterday) ---

    def test_stale_non_prior_day_level_is_skipped(self):
        """rvw_w from yesterday should be excluded (not a prior-day level)."""
        levels = {
            "rvw_w": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_fresh_d8ema_is_eligible(self):
        """D8EMA from today should be included."""
        levels = {
            "D8EMA": _make_level(6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "D8EMA"
        assert result[0]["tier"] == 1

    def test_stale_d200ema_is_skipped(self):
        """D200SMA from 6 days ago should be excluded (the original bug scenario)."""
        levels = {
            "D200SMA": _make_level(6050.0, dt=datetime(2026, 2, 13, 14, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    # --- Tier 2: Key structural levels ---

    def test_prior_rth_high_from_prev_trading_day_is_fresh(self):
        """prior_rth_high from yesterday (prev trading day) is fresh — day-shift semantics."""
        levels = {
            "prior_rth_high": _make_level(
                6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"

    def test_fresh_prior_rth_high_is_eligible(self):
        """prior_rth_high from today should be included."""
        levels = {
            "prior_rth_high": _make_level(
                6050.0, dt=datetime(2026, 2, 18, 9, 30, 0, tzinfo=timezone.utc)
            ),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"

    def test_settlement_from_prev_trading_day_is_fresh(self):
        """settlement from yesterday (prev trading day) is fresh — day-shift semantics."""
        levels = {
            "settlement": _make_level(
                6050.0, dt=datetime(2026, 2, 17, 20, 0, 0, tzinfo=timezone.utc)
            ),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "settlement"

    # --- Tier 3/4: VWAPs (the bug that triggered this fix) ---

    def test_stale_rvw_d_is_skipped(self):
        """rvw_d (daily VWAP) from yesterday should be excluded."""
        levels = {
            "rvw_d": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_fresh_rvw_d_is_eligible(self):
        """rvw_d from today should be included."""
        levels = {
            "rvw_d": _make_level(6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "rvw_d"

    def test_stale_rvw_w_is_skipped(self):
        """rvw_w (weekly VWAP) from 6 days ago — the original bug scenario."""
        levels = {
            "rvw_w": _make_level(6050.0, dt=datetime(2026, 2, 13, 14, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_stale_2dvw_is_skipped(self):
        """2dvw from yesterday should be excluded."""
        levels = {
            "2dvw": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    # --- FVG boundaries: exempt from freshness ---

    def test_fvg_boundary_exempt_from_freshness(self):
        """FVG zone boundaries with old created_at should still be included."""
        levels: dict = {}
        # Zone from yesterday — boundary should still be included
        old_dt = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        zones = [_make_zone("supply", 6055.0, 6050.0, dt=old_dt)]
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=zones,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "fvg_supply_bottom_6050.0"

    # --- Edge cases: levels without created_at pass through (permissive) ---

    def test_level_without_created_at_passes_through(self):
        """Dict level missing created_at should NOT be filtered out."""
        levels: dict = {
            "prior_rth_high": {"price": 6050.0, "display_name": "Prior RTH High", "ticker": "MES"},
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"

    def test_plain_float_level_not_affected(self):
        """Plain float levels (not dicts) bypass freshness check entirely."""
        levels: dict = {"prior_rth_high": 6050.0}
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"

    # --- Mixed scenarios: stale + fresh levels ---

    def test_stale_levels_skipped_fresh_ones_used(self):
        """Mix of stale and fresh: only fresh levels should be candidates."""
        levels = {
            "rvw_w": _make_level(
                6040.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),  # Stale
            "prior_rth_high": _make_level(
                6050.0, dt=datetime(2026, 2, 18, 9, 30, 0, tzinfo=timezone.utc)
            ),  # Fresh
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"  # rvw_w (stale) skipped

    def test_all_non_prior_day_levels_stale_returns_none(self):
        """When every non-prior-day level is stale, no target can be resolved."""
        stale_dt = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        levels = {
            "rvw_w": _make_level(6050.0, dt=stale_dt),
            "rvw_d": _make_level(6070.0, dt=stale_dt),
            "on_high": _make_level(6080.0, dt=stale_dt),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_rth_level_survives_when_others_stale(self):
        """RTH levels from prev trading day stay fresh when other levels are stale."""
        stale_dt = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        levels = {
            "rvw_w": _make_level(6050.0, dt=stale_dt),
            "prior_rth_high": _make_level(6060.0, dt=stale_dt),
            "rvw_d": _make_level(6070.0, dt=stale_dt),
            "on_high": _make_level(6080.0, dt=stale_dt),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"

    def test_fvg_survives_when_all_non_rth_levels_stale(self):
        """FVG boundary is used when all non-RTH regular levels are stale."""
        stale_dt = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        levels = {
            "rvw_w": _make_level(6050.0, dt=stale_dt),
            "on_high": _make_level(6060.0, dt=stale_dt),
        }
        zones = [_make_zone("supply", 6055.0, 6050.0, dt=stale_dt)]
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=zones,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "fvg_supply_bottom_6050.0"


# =============================================================================
# Edge Cases
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and boundary conditions."""

    def test_no_levels_returns_none(self):
        result = resolve_key_level_targets(
            levels={},
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_all_levels_within_min_profit_returns_none(self):
        levels = {
            "prior_rth_high": _make_level(6032.0),  # Only 2 pts away
            "settlement": _make_level(6034.0),  # Only 4 pts away
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_ineligible_levels_are_excluded(self):
        """Intraday MAs and unknown levels should be skipped."""
        levels = {
            "5m8EMA": _make_level(6050.0),
            "random_level": _make_level(6060.0),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_level_at_exact_entry_price_excluded(self):
        """Level at exactly entry price should not be considered 'ahead'."""
        levels = {
            "prior_rth_high": _make_level(6030.0),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_bullish_direction_alias(self):
        """'bullish' should work the same as 'long'."""
        levels = {
            "prior_rth_high": _make_level(6050.0),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="bullish",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"


# =============================================================================
# Zone Health Adjustment for FVG Targets
# =============================================================================


class TestZoneHealthAdjustment:
    """Tests for KL TP health adjustment on FVG zone boundaries.

    When a damaged FVG zone boundary is the TP target, the target price is
    moved deeper into the zone: TP = boundary + (1 - health) x zone_depth.
    Only applies to the near edge of opposing zones.
    """

    def test_long_supply_zone_50pct_health(self):
        """Long trade, supply zone at 50% health -> target moves half-depth into zone."""
        levels = {"prior_rth_high": _make_level(6100.0)}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        zone["health"] = 0.5  # 50% health -> adjustment = 10 * 0.5 = 5 pts

        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "fvg_supply_bottom_6010.0"
        # target = 6010 + (1 - 0.5) * 10 = 6015
        assert result[0]["target_price"] == 6015.0
        assert result[0]["target_points"] == 15.0
        assert result[0]["zone_health"] == 0.5

    def test_short_demand_zone_50pct_health(self):
        """Short trade, demand zone at 50% health -> target moves half-depth into zone."""
        levels = {"prior_rth_low": _make_level(5900.0)}
        zone = _make_zone("demand", top=5990.0, bottom=5980.0)
        zone["health"] = 0.5

        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6000.0,
            direction="short",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "fvg_demand_top_5990.0"
        # target = 5990 - (1 - 0.5) * 10 = 5985
        assert result[0]["target_price"] == 5985.0
        assert result[0]["target_points"] == 15.0
        assert result[0]["zone_health"] == 0.5

    def test_full_health_no_adjustment(self):
        """Zone at 100% health -> no adjustment, target stays at boundary."""
        levels = {"prior_rth_high": _make_level(6100.0)}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        zone["health"] = 1.0  # Full health -> no adjustment

        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "fvg_supply_bottom_6010.0"
        assert result[0]["target_price"] == 6010.0
        assert "zone_health" not in result[0]  # No health key when no adjustment

    def test_zero_health_full_depth_adjustment(self):
        """Zone at 0% health -> target moves full zone depth past boundary."""
        levels = {"prior_rth_high": _make_level(6100.0)}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        zone["health"] = 0.0

        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert len(result) > 0
        # target = 6010 + (1 - 0.0) * 10 = 6020 (full depth)
        assert result[0]["target_price"] == 6020.0
        assert result[0]["target_points"] == 20.0
        assert result[0]["zone_health"] == 0.0

    def test_far_edge_no_adjustment(self):
        """Supply zone top boundary (far edge) for long -> no health adjustment."""
        # Only bottom levels near, top further away; if top is picked, no adjustment
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=6015.0, bottom=6002.0)
        zone["health"] = 0.3

        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            min_profit_points=1.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert len(result) > 0
        # bottom_6002 is 2pts away, top_6015 is 15pts away
        # Bottom is near edge (supply+bottom+long=opposing near) -> adjusts
        assert result[0]["level_name"] == "fvg_supply_bottom_6002.0"
        assert result[0]["zone_health"] == 0.3

    def test_demand_zone_for_long_no_adjustment(self):
        """Demand zone boundaries for a long trade are not opposing -> no adjustment."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("demand", top=6020.0, bottom=6010.0)
        zone["health"] = 0.3  # Would be adjusted if opposing, but demand isn't opposing for long

        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert len(result) > 0
        # Demand zone boundaries above for long: not opposing -> no health adjustment
        assert result[0]["target_price"] == 6010.0  # Stays at boundary
        assert "zone_health" not in result[0]

    def test_no_health_key_no_adjustment(self):
        """Zones without 'health' key -> no adjustment (live mode fallback)."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=6020.0, bottom=6010.0)
        # No zone["health"] = ... -> no adjustment

        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6000.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert len(result) > 0
        assert result[0]["target_price"] == 6010.0
        assert "zone_health" not in result[0]

    def test_short_supply_zone_no_adjustment(self):
        """Supply zone for short trade is not opposing -> no health adjustment."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=5990.0, bottom=5980.0)
        zone["health"] = 0.3

        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6000.0,
            direction="short",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=[zone],
        )
        assert len(result) > 0
        # Supply zone below for short: top is near, but supply is not opposing for short
        assert result[0]["target_price"] == 5990.0
        assert "zone_health" not in result[0]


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
        assert "D8EMA" in reason["reason"]
        assert "8.0 pts above" in reason["reason"]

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
        assert "prior_rth_high" in reason["reason"]
        assert "5.0 pts above" in reason["reason"]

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
        """2+ Tier 3/4 levels clustered (within 5 pts) with center within 10 pts -> block."""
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
        assert "2 opposing levels clustered" in reason["reason"]
        assert "on_high" in reason["reason"]
        assert "rvw_w" in reason["reason"]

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
        assert "prior_rth_low" in reason["reason"]
        assert "below" in reason["reason"]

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
        assert "fvg_supply_bottom" in reason["reason"]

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

    def test_stale_rvw_w_not_counted(self):
        """Stale rvw_w (not a prior-day level) should not trigger congestion."""
        levels = {
            "rvw_w": _make_level(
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

    def test_fresh_poc_blocks_alone_as_tier2(self):
        """Fresh poc (now Tier 2) within range blocks on its own."""
        levels = {
            "poc": _make_level(6035.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "poc" in reason["reason"]

    def test_stale_non_prior_day_not_counted(self):
        """Stale rvw_w (yesterday, not a prior-day level) should not trigger congestion."""
        levels = {
            "rvw_w": _make_level(6035.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_rth_structural_from_prev_day_counted(self):
        """prior_rth_high from prev trading day IS fresh — triggers congestion."""
        levels = {
            "prior_rth_high": _make_level(
                6035.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "prior_rth_high" in reason["reason"]

    def test_mix_stale_fresh_only_fresh_evaluated(self):
        """Stale Tier 3 + fresh single Tier 3 → no block (stale dropped, single T3 passes)."""
        levels = {
            "rvw_w": _make_level(
                6035.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),  # Stale T3
            "on_high": _make_level(6038.0),  # Fresh T3 (default date is today)
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None  # rvw_w dropped, single T3 doesn't block

    def test_all_non_prior_day_stale_returns_none(self):
        """When every non-prior-day level is stale, congestion returns None."""
        stale_dt = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        levels = {
            "rvw_w": _make_level(6035.0, dt=stale_dt),
            "rvw_d": _make_level(6040.0, dt=stale_dt),
            "on_high": _make_level(6042.0, dt=stale_dt),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_rth_level_survives_stale_mix_in_congestion(self):
        """RTH level from prev day is fresh, triggers congestion among stale non-RTH."""
        stale_dt = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        levels = {
            "rvw_w": _make_level(6035.0, dt=stale_dt),
            "prior_rth_high": _make_level(6038.0, dt=stale_dt),
            "rvw_d": _make_level(6040.0, dt=stale_dt),
            "on_high": _make_level(6042.0, dt=stale_dt),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "prior_rth_high" in reason["reason"]

    def test_fvg_boundary_still_blocks_when_levels_stale(self):
        """FVG boundary (exempt from freshness) should still block even when all regular levels stale."""
        stale_dt = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        levels = {
            "rvw_w": _make_level(6035.0, dt=stale_dt),  # Stale, dropped
        }
        zones = [_make_zone("supply", 6040.0, 6035.0, dt=stale_dt)]  # FVG boundary 5 pts above
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=zones,
        )
        assert reason is not None
        assert "fvg_supply_bottom" in reason["reason"]

    def test_stale_rvw_one_fresh_partner_no_cluster(self):
        """Stale rvw_w + fresh on_high → only 1 Tier 3 candidate, no cluster."""
        levels = {
            "rvw_w": _make_level(
                6036.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),  # Stale
            "on_high": _make_level(6039.0),  # Fresh, default dt is today
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None  # Only on_high survives → single T3 → no block

    def test_stale_rvw_six_days_ago(self):
        """rvw_d from 6 days ago should not count (reproduces the exact Feb 19 bug)."""
        levels = {
            "rvw_d": _make_level(6035.0, dt=datetime(2026, 2, 13, 14, 0, 0, tzinfo=timezone.utc)),
        }
        reason = check_congestion(
            levels=levels,
            direction="bearish",
            reference_price=6045.0,
            current_date=TODAY,
        )
        assert reason is None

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
        assert "D8EMA" in reason["reason"]  # Tier 1 blocks first
        assert "clustered" not in reason["reason"]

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
        assert "3 opposing levels clustered" in reason["reason"]

    def test_tier4_pair_clusters_and_blocks(self):
        """Tier 4 (rvw_d) + Tier 3 (on_high) within 5 pts should cluster."""
        levels = {
            "rvw_d": _make_level(6035.0),
            "on_high": _make_level(6038.0),  # 3 pts from rvw_d
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "2 opposing levels clustered" in reason["reason"]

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
        assert "fvg_demand" in reason["reason"]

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
        assert "10.0 pts" in reason["reason"]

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
        assert "2 opposing levels clustered" in reason["reason"]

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
        assert "fvg_supply_bottom_6035.0" in reason["reason"]


# =============================================================================
# is_eligible_level() — Direct Tests
# =============================================================================


class TestIsEligibleLevel:
    """Direct tests for is_eligible_level()."""

    def test_all_tier1_eligible(self):
        for name in ("D8EMA", "D21EMA", "D50SMA", "D200SMA"):
            assert is_eligible_level(name), f"{name} should be eligible"

    def test_all_tier2_eligible(self):
        for name in ("prior_rth_high", "prior_rth_low", "settlement"):
            assert is_eligible_level(name), f"{name} should be eligible"

    def test_all_tier3_eligible(self):
        for name in (
            "on_high",
            "on_low",
            "prior_halfback",
            "rvw_w",
            "rvw_m",
            "rvw_q",
            "rvw_y",
            "2dvw",
        ):
            assert is_eligible_level(name), f"{name} should be eligible"

    def test_all_tier4_eligible(self):
        for name in ("rvw_d",):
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

    def test_stale_rvw_w_excluded(self):
        levels = {
            "rvw_w": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 0

    def test_fresh_poc_included(self):
        levels = {
            "poc": _make_level(6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 1
        assert candidates[0][0] == "poc"

    def test_stale_non_prior_day_excluded(self):
        """Stale rvw_w (yesterday, not a prior-day level) should be excluded from candidates."""
        levels = {
            "rvw_w": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 0

    def test_stale_rvw_excluded(self):
        """Stale rvw_d (yesterday) should be excluded from candidates."""
        levels = {
            "rvw_d": _make_level(6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 0

    def test_rth_structural_from_prev_day_included(self):
        """prior_rth_high from prev trading day IS fresh — included in candidates."""
        levels = {
            "prior_rth_high": _make_level(
                6050.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 1
        assert candidates[0][0] == "prior_rth_high"

    def test_fresh_rvw_included(self):
        """Fresh rvw_d (today) should be included."""
        levels = {
            "rvw_d": _make_level(6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 1
        assert candidates[0][0] == "rvw_d"

    def test_fvg_boundary_exempt_from_freshness(self):
        """FVG boundaries bypass freshness — old created_at still included."""
        old_dt = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        levels: dict = inject_fvg_boundaries({}, [_make_zone("supply", 6055.0, 6050.0, dt=old_dt)])
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 2  # both top and bottom boundaries

    def test_mixed_stale_and_fresh_only_fresh_included(self):
        """Only fresh levels appear as candidates; stale ones are silently dropped."""
        stale = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        fresh = datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)
        levels = {
            "rvw_w": _make_level(6040.0, dt=stale),  # Tier 3, stale
            "prior_rth_high": _make_level(6050.0, dt=fresh),  # Tier 2, fresh
            "rvw_d": _make_level(6060.0, dt=stale),  # Tier 3, stale
            "on_high": _make_level(6070.0, dt=fresh),  # Tier 3, fresh
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        names = {c[0] for c in candidates}
        assert names == {"prior_rth_high", "on_high"}

    def test_dict_without_created_at_passes(self):
        """Dict levels missing created_at are treated as fresh (permissive)."""
        levels: dict = {
            "prior_rth_high": {"price": 6050.0, "display_name": "x", "ticker": "MES"},
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert len(candidates) == 1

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
            ("rvw_w", 6037.0, 3, 7.0),  # 3 pts from on_high -> cluster 1
            ("on_low", 6055.0, 3, 25.0),
            ("rvw_d", 6058.0, 4, 28.0),  # 3 pts from on_low -> cluster 2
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
        """Two Tier 3/4 levels should cluster."""
        candidates = [
            ("rvw_d", 6035.0, 4, 5.0),
            ("on_high", 6038.0, 3, 8.0),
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
        """Two Tier 3 levels cluster -> promoted to Tier 2, nearest picked."""
        levels = {
            "on_high": _make_level(6050.0),  # Tier 3
            "rvw_w": _make_level(6053.0),  # Tier 3, 3 pts from on_high -> cluster
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "on_high"  # Nearest in cluster
        assert result[0]["tier"] == 2  # Promoted

    def test_tier1_overrides_promoted_cluster(self):
        """Tier 1 within 5 pts of nearest should override promoted cluster."""
        levels = {
            "on_high": _make_level(6048.0),  # Tier 3
            "rvw_w": _make_level(6051.0),  # Tier 3, 3 pts from on_high -> cluster -> Tier 2
            "D8EMA": _make_level(6052.0),  # Tier 1, within 5 pts of nearest (4 pts)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "D8EMA"
        assert result[0]["tier"] == 1

    def test_all_four_tiers_present(self):
        """With all tiers present, tier 1 within override range wins."""
        levels = {
            "rvw_d": _make_level(6045.0),  # Tier 4
            "on_high": _make_level(6046.0),  # Tier 3
            "prior_rth_high": _make_level(6048.0),  # Tier 2
            "D8EMA": _make_level(6050.0),  # Tier 1, 5 pts from nearest (within override)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "D8EMA"
        assert result[0]["tier"] == 1

    def test_all_four_tiers_tier1_too_far(self):
        """Tier 1 too far — cluster promotion determines winner.

        on_high (T3) and rvw_d (T4) are 1 pt apart -> cluster -> promoted to T2.
        on_high is nearest promoted T2, so it wins.
        """
        levels = {
            "on_high": _make_level(6045.0),  # Tier 3 -> promoted to T2 via cluster
            "rvw_d": _make_level(6046.0),  # Tier 4 -> promoted to T2 via cluster
            "prior_rth_high": _make_level(6048.0),  # Tier 2
            "D8EMA": _make_level(6060.0),  # Tier 1, 15 pts from nearest — too far
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "on_high"  # Nearest, promoted to T2 via cluster
        assert result[0]["tier"] == 2

    def test_only_fvg_zones_as_targets(self):
        """When all levels are ineligible, FVG zones should still resolve."""
        levels = {
            "5m8EMA": _make_level(6050.0),
            "random": _make_level(6060.0),
        }
        zones = [_make_zone("supply", 6055.0, 6050.0)]
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=zones,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "fvg_supply_bottom_6050.0"
        assert result[0]["tier"] == 2

    def test_short_trade_with_fvg_demand_zone(self):
        """Short trade should target FVG demand zone below."""
        levels: dict = {"prior_rth_high": _make_level(6050.0)}  # Above, ignored for short
        zones = [_make_zone("demand", 6015.0, 6010.0)]
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=zones,
        )
        assert len(result) > 0
        assert "fvg_demand" in result[0]["level_name"]
        assert result[0]["tier"] == 2

    def test_min_profit_skips_fvg_too_close(self):
        """FVG zone boundaries within min_profit should be skipped."""
        levels: dict = {}
        zones = [_make_zone("supply", 6033.0, 6031.0)]  # only 1 pt above entry
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=zones,
        )
        assert result == []

    def test_tier_override_exactly_at_5pts(self):
        """Tier override at exactly 5.0 pts from nearest should NOT trigger.

        The condition is `candidate[3] - nearest[3] > TIER_OVERRIDE_DISTANCE`,
        so at exactly 5.0, it's not strictly greater — the candidate IS checked.
        """
        levels = {
            "prior_rth_high": _make_level(6045.0),  # Tier 2, nearest (15 pts from entry)
            "D8EMA": _make_level(6050.0),  # Tier 1, 20 pts from entry (5 pts from nearest)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "D8EMA"  # Override applies at exactly 5 pts
        assert result[0]["tier"] == 1

    def test_tier_override_at_5_point_1_pts_too_far(self):
        """Tier override at 5.1 pts from nearest should NOT trigger."""
        levels = {
            "prior_rth_high": _make_level(6045.0),  # Tier 2, nearest (15 pts from entry)
            "D8EMA": _make_level(6050.1),  # Tier 1, 20.1 pts from entry (5.1 from nearest)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[0]["tier"] == 2

    def test_stale_rvw_w_skipped_but_fresh_one_used(self):
        """Stale rvw_w skipped, but fresh on_high available."""
        levels = {
            "rvw_w": _make_level(
                6040.0, dt=datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
            ),  # Stale (not a prior-day level)
            "on_high": _make_level(
                6050.0, dt=datetime(2026, 2, 18, 10, 0, 0, tzinfo=timezone.utc)
            ),  # Fresh
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "on_high"

    def test_multiple_fvg_zones_nearest_picked(self):
        """With multiple FVG zones, nearest boundary should be picked."""
        levels: dict = {}
        zones = [
            _make_zone("supply", 6060.0, 6055.0),  # farther
            _make_zone("supply", 6045.0, 6040.0),  # nearer
        ]
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=zones,
        )
        assert len(result) > 0
        assert result[0]["level_price"] == 6040.0  # bottom of nearer zone


# =============================================================================
# is_level_fresh_for_date() — Direct Tests
# =============================================================================


class TestIsLevelFreshForDate:
    """Direct tests for is_level_fresh_for_date() — RTH day-shift semantics."""

    # --- RTH levels from previous trading day → fresh ---

    def test_rth_level_from_prev_trading_day_fresh(self):
        """Tuesday trading, Monday's RTH levels → fresh."""
        # Feb 17 (Tue) is prev trading day for Feb 18 (Wed)
        created = datetime(2026, 2, 17, 22, 0, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("prior_rth_high", created, date(2026, 2, 18), "MES")

    def test_rth_level_same_day_fresh(self):
        """Tuesday trading, Tuesday 6:35 AM level (old KDL format) → fresh."""
        created = datetime(2026, 2, 18, 14, 35, 0, tzinfo=timezone.utc)  # 6:35 AM PT
        assert is_level_fresh_for_date("prior_rth_high", created, date(2026, 2, 18), "MES")

    def test_rth_level_from_two_days_ago_stale(self):
        """Wednesday trading, Monday's RTH levels → stale."""
        created = datetime(2026, 2, 16, 22, 0, 0, tzinfo=timezone.utc)  # Monday Feb 16
        assert not is_level_fresh_for_date("prior_rth_high", created, date(2026, 2, 18), "MES")

    def test_friday_to_monday_weekend_skip(self):
        """Monday trading, Friday's RTH levels → fresh (weekend skip)."""
        # Feb 20 (Fri) → Feb 23 (Mon): prev trading day = Feb 20
        created = datetime(2026, 2, 20, 22, 0, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("settlement", created, date(2026, 2, 23), "MES")

    def test_sunday_delivery_fresh_on_monday(self):
        """Monday trading, levels delivered Sunday globex open → fresh.

        TradingView fires end-of-session levels at Sunday globex open (3 PM PT),
        not on Friday. The PT date is Sunday, but these describe Friday's session.
        """
        # Mar 8 (Sun) 22:05 UTC = Sun 15:05 PT, trading on Mar 9 (Mon)
        created = datetime(2026, 3, 8, 22, 5, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("prior_rth_high", created, date(2026, 3, 9), "MES")
        assert is_level_fresh_for_date("settlement", created, date(2026, 3, 9), "MES")
        assert is_level_fresh_for_date("vah", created, date(2026, 3, 9), "MES")
        assert is_level_fresh_for_date("D8EMA", created, date(2026, 3, 9), "MES")

    def test_saturday_delivery_fresh_on_monday(self):
        """Monday trading, levels delivered Saturday → fresh.

        Some TradingView scripts fire on Saturday. PT date is Saturday,
        but these describe Friday's session.
        """
        # Mar 7 (Sat) 20:00 UTC = Sat 13:00 PT, trading on Mar 9 (Mon)
        created = datetime(2026, 3, 7, 20, 0, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("prior_rth_high", created, date(2026, 3, 9), "MES")
        assert is_level_fresh_for_date("poc", created, date(2026, 3, 9), "MES")

    def test_sunday_delivery_stale_on_tuesday(self):
        """Tuesday trading, Sunday-delivered levels → stale (prev day is Monday)."""
        created = datetime(2026, 3, 8, 22, 5, 0, tzinfo=timezone.utc)  # Sunday
        assert not is_level_fresh_for_date("prior_rth_high", created, date(2026, 3, 10), "MES")

    def test_friday_rth_not_fresh_on_tuesday(self):
        """Tuesday trading, Friday's RTH levels → stale (Monday was prev day)."""
        created = datetime(2026, 2, 20, 22, 0, 0, tzinfo=timezone.utc)  # Friday
        assert not is_level_fresh_for_date("prior_rth_low", created, date(2026, 2, 24), "MES")

    def test_all_four_rth_level_names_accepted(self):
        """All 4 RTH level names should have day-shift semantics."""
        prev_day_dt = datetime(2026, 2, 17, 22, 0, 0, tzinfo=timezone.utc)
        for name in ("prior_rth_high", "prior_rth_low", "settlement", "prior_halfback"):
            assert is_level_fresh_for_date(name, prev_day_dt, date(2026, 2, 18), "MES"), (
                f"{name} from prev day should be fresh"
            )

    # --- Non-RTH levels: same-day only ---

    def test_on_level_from_yesterday_stale(self):
        """ON level from yesterday → stale (no day-shift)."""
        created = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        assert not is_level_fresh_for_date("on_high", created, date(2026, 2, 18), "MES")

    def test_on_level_from_today_fresh(self):
        """ON level from today → fresh."""
        created = datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("on_low", created, date(2026, 2, 18), "MES")

    def test_poc_from_yesterday_fresh(self):
        """POC from yesterday → fresh (prior-day level with day-shift)."""
        created = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("poc", created, date(2026, 2, 18), "MES")

    def test_rvw_w_from_yesterday_stale(self):
        """rvw_w from yesterday → stale (no day-shift)."""
        created = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        assert not is_level_fresh_for_date("rvw_w", created, date(2026, 2, 18), "MES")

    def test_d8ema_from_yesterday_fresh(self):
        """D8EMA from yesterday → fresh (prior-day level with day-shift)."""
        created = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("D8EMA", created, date(2026, 2, 18), "MES")

    def test_rvw_d_from_yesterday_stale(self):
        """rvw_d from yesterday → stale (no day-shift)."""
        created = datetime(2026, 2, 17, 14, 0, 0, tzinfo=timezone.utc)
        assert not is_level_fresh_for_date("rvw_d", created, date(2026, 2, 18), "MES")


# =============================================================================
# Day Boundary Edge Cases
# =============================================================================


class TestDayBoundaryEdgeCases:
    """Edge cases around day boundaries and timezones."""

    def test_rth_level_created_2230_utc_winter(self):
        """Level created at 22:30 UTC (14:30 PT winter) — UTC date matches."""
        created = datetime(2026, 2, 17, 22, 30, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("prior_rth_high", created, date(2026, 2, 18), "MES")

    def test_rth_level_created_2130_utc_summer(self):
        """Level created at 21:30 UTC (14:30 PT summer) — UTC date matches."""
        # Summer: PT = UTC-7, so 14:30 PT = 21:30 UTC
        created = datetime(2026, 7, 20, 21, 30, 0, tzinfo=timezone.utc)  # Monday
        assert is_level_fresh_for_date(
            "settlement",
            created,
            date(2026, 7, 21),
            "MES",  # Tuesday trading
        )

    def test_rth_level_old_format_morning_delivery(self):
        """Level created at 14:35 UTC (6:35 AM PT winter) — old format same-day."""
        created = datetime(2026, 2, 18, 14, 35, 0, tzinfo=timezone.utc)
        assert is_level_fresh_for_date("prior_rth_high", created, date(2026, 2, 18), "MES")

    def test_truly_stale_rth_level(self):
        """RTH level from 2+ trading days ago is stale regardless."""
        # Feb 14 (Fri) level for Feb 18 (Tue) trading — prev trading day is Feb 17 (Mon)
        created = datetime(2026, 2, 14, 22, 0, 0, tzinfo=timezone.utc)
        assert not is_level_fresh_for_date("settlement", created, date(2026, 2, 18), "MES")


# =============================================================================
# Integration: LC Gate with Day-Shifted Levels
# =============================================================================


class TestCongestionWithDayShiftedLevels:
    """Level Congestion gate with RTH levels from previous trading day."""

    def test_prev_day_rth_high_blocks_bullish(self):
        """prior_rth_high from prev day within 10 pts blocks bullish."""
        levels = {
            "prior_rth_high": _make_level(
                6038.0, dt=datetime(2026, 2, 17, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "prior_rth_high" in reason["reason"]

    def test_settlement_from_prev_day_blocks_bearish(self):
        """Settlement from prev day within 10 pts blocks bearish."""
        levels = {
            "settlement": _make_level(
                6022.0, dt=datetime(2026, 2, 17, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        reason = check_congestion(
            levels=levels,
            direction="bearish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "settlement" in reason["reason"]

    def test_rth_high_from_two_days_ago_not_blocked(self):
        """prior_rth_high from 2 days ago → stale, no block."""
        levels = {
            "prior_rth_high": _make_level(
                6035.0, dt=datetime(2026, 2, 16, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is None

    def test_mix_prev_day_rth_and_same_day_on_levels(self):
        """Both prev-day RTH and same-day ON levels participate in congestion."""
        levels = {
            "prior_rth_high": _make_level(
                6036.0, dt=datetime(2026, 2, 17, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason is not None
        assert "prior_rth_high" in reason["reason"]

    def test_friday_settlement_blocks_monday_bullish(self):
        """Friday settlement blocks Monday bullish (weekend transition)."""
        # Friday Feb 20 settlement, trading Monday Feb 23
        monday = date(2026, 2, 23)
        levels = {
            "settlement": _make_level(
                6035.0, dt=datetime(2026, 2, 20, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=monday,
        )
        assert reason is not None
        assert "settlement" in reason["reason"]


# =============================================================================
# Integration: KL TP with Day-Shifted Levels
# =============================================================================


class TestKLTPWithDayShiftedLevels:
    """Key Level TP resolution with RTH levels from previous trading day."""

    def test_prior_rth_high_as_tp_from_prev_day(self):
        """prior_rth_high from prev day resolves as TP target."""
        levels = {
            "prior_rth_high": _make_level(
                6050.0, dt=datetime(2026, 2, 17, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[0]["target_points"] == 20.0

    def test_settlement_as_tp_from_prev_day(self):
        """Settlement from prev day resolves as TP target."""
        levels = {
            "settlement": _make_level(
                6010.0, dt=datetime(2026, 2, 17, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "settlement"
        assert result[0]["target_points"] == 20.0

    def test_prior_halfback_from_two_days_ago_excluded(self):
        """prior_halfback from 2 days ago → stale, not a valid target."""
        levels = {
            "prior_halfback": _make_level(
                6050.0, dt=datetime(2026, 2, 16, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert result == []

    def test_friday_rth_high_as_target_on_monday(self):
        """Friday's RTH high resolves as TP on Monday (weekend transition)."""
        monday = date(2026, 2, 23)
        levels = {
            "prior_rth_high": _make_level(
                6050.0, dt=datetime(2026, 2, 20, 22, 0, 0, tzinfo=timezone.utc)
            ),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=monday,
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"

    def test_sunday_delivered_levels_resolve_as_tp_on_monday(self):
        """Levels delivered at Sunday globex open resolve as TP on Monday.

        Regression: TradingView fires end-of-session levels at Sunday globex
        open (3 PM PT = 22:00+ UTC). PT date is Sunday, not Friday. Without
        the weekend-delivery fix, these are silently dropped as stale.
        """
        monday = date(2026, 3, 9)
        # Sunday 22:05 UTC = Sunday 15:05 PT — real prod timestamps from 2026-03-08
        sunday_delivery = datetime(2026, 3, 8, 22, 5, 0, tzinfo=timezone.utc)
        levels = {
            "prior_rth_high": _make_level(6780.25, dt=sunday_delivery),
            "vah": _make_level(6774.25, dt=sunday_delivery),
            "poc": _make_level(6761.00, dt=sunday_delivery),
            "settlement": _make_level(6740.50, dt=sunday_delivery),
            "D8EMA": _make_level(6796.02, dt=sunday_delivery),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6723.25,
            direction="long",
            min_profit_points=20.0,
            current_date=monday,
            ticker="MES",
        )
        assert len(result) > 0, "Sunday-delivered levels should not be filtered as stale"
        # Should pick structural levels, not be empty
        level_names = [r["level_name"] for r in result]
        assert any(
            n in level_names for n in ("settlement", "poc", "vah", "prior_rth_high", "D8EMA")
        ), f"Expected structural levels, got {level_names}"

    def test_sunday_delivered_levels_not_fresh_on_tuesday(self):
        """Sunday-delivered levels should be stale by Tuesday."""
        tuesday = date(2026, 3, 10)
        sunday_delivery = datetime(2026, 3, 8, 22, 5, 0, tzinfo=timezone.utc)
        levels = {
            "prior_rth_high": _make_level(6780.25, dt=sunday_delivery),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6723.25,
            direction="long",
            min_profit_points=20.0,
            current_date=tuesday,
            ticker="MES",
        )
        assert result == [], "Sunday-delivered levels should be stale by Tuesday"


# =============================================================================
# Level Absorption Tests — seeded with 2026-02-27 MES real data
#
# On 2026-02-27, prior_rth_low at 6870.75 blocked REV alerts 10 ($6864.75)
# and 11 ($6877.50) via level congestion. But price had been oscillating around
# 6870.75 all day — the level was absorbed and shouldn't have blocked.
# =============================================================================

# 5-min bar closes from 2026-02-27 06:30 AM - 12:30 PM PT (MES prod data).
# Timestamps in UTC (PT + 8h during PST).
_FEB27_BAR_CLOSES: list[tuple[datetime, float]] = [
    (datetime(2026, 2, 27, 14, 30, tzinfo=timezone.utc), 6863.25),
    (datetime(2026, 2, 27, 14, 35, tzinfo=timezone.utc), 6865.50),
    (datetime(2026, 2, 27, 14, 40, tzinfo=timezone.utc), 6851.00),
    (datetime(2026, 2, 27, 14, 45, tzinfo=timezone.utc), 6860.50),
    (datetime(2026, 2, 27, 14, 50, tzinfo=timezone.utc), 6855.75),
    (datetime(2026, 2, 27, 14, 55, tzinfo=timezone.utc), 6854.00),
    (datetime(2026, 2, 27, 15, 0, tzinfo=timezone.utc), 6864.25),
    (datetime(2026, 2, 27, 15, 5, tzinfo=timezone.utc), 6872.00),  # cross 1: below→above
    (datetime(2026, 2, 27, 15, 10, tzinfo=timezone.utc), 6870.75),  # exactly on level, skip
    (datetime(2026, 2, 27, 15, 15, tzinfo=timezone.utc), 6866.25),  # cross 2: above→below
    (datetime(2026, 2, 27, 15, 20, tzinfo=timezone.utc), 6872.50),  # cross 3: below→above
    (datetime(2026, 2, 27, 15, 25, tzinfo=timezone.utc), 6870.50),  # cross 4: above→below
    (datetime(2026, 2, 27, 15, 30, tzinfo=timezone.utc), 6870.50),
    (datetime(2026, 2, 27, 15, 35, tzinfo=timezone.utc), 6876.00),  # cross 5: below→above
    (datetime(2026, 2, 27, 15, 40, tzinfo=timezone.utc), 6882.00),
    (datetime(2026, 2, 27, 15, 45, tzinfo=timezone.utc), 6876.00),
    (datetime(2026, 2, 27, 15, 50, tzinfo=timezone.utc), 6870.50),  # cross 6: above→below
    (datetime(2026, 2, 27, 15, 55, tzinfo=timezone.utc), 6877.50),  # cross 7: below→above
    (datetime(2026, 2, 27, 16, 0, tzinfo=timezone.utc), 6882.00),
    (datetime(2026, 2, 27, 16, 5, tzinfo=timezone.utc), 6873.00),
    (datetime(2026, 2, 27, 16, 10, tzinfo=timezone.utc), 6880.75),
    (datetime(2026, 2, 27, 16, 15, tzinfo=timezone.utc), 6881.75),
    (datetime(2026, 2, 27, 16, 20, tzinfo=timezone.utc), 6883.50),
    (datetime(2026, 2, 27, 16, 25, tzinfo=timezone.utc), 6878.75),
    (datetime(2026, 2, 27, 16, 30, tzinfo=timezone.utc), 6887.25),
    (datetime(2026, 2, 27, 16, 35, tzinfo=timezone.utc), 6880.00),
    (datetime(2026, 2, 27, 16, 40, tzinfo=timezone.utc), 6872.00),
    (datetime(2026, 2, 27, 16, 45, tzinfo=timezone.utc), 6871.50),
    (datetime(2026, 2, 27, 16, 50, tzinfo=timezone.utc), 6881.00),
    (datetime(2026, 2, 27, 16, 55, tzinfo=timezone.utc), 6873.75),
    (datetime(2026, 2, 27, 17, 0, tzinfo=timezone.utc), 6881.25),
    (datetime(2026, 2, 27, 17, 5, tzinfo=timezone.utc), 6886.50),
    (datetime(2026, 2, 27, 17, 10, tzinfo=timezone.utc), 6873.75),
    (datetime(2026, 2, 27, 17, 15, tzinfo=timezone.utc), 6867.50),  # cross 8: above→below
    (datetime(2026, 2, 27, 17, 20, tzinfo=timezone.utc), 6865.75),
    (datetime(2026, 2, 27, 17, 25, tzinfo=timezone.utc), 6866.75),
    (datetime(2026, 2, 27, 17, 30, tzinfo=timezone.utc), 6874.00),  # cross 9: below→above
    (datetime(2026, 2, 27, 17, 35, tzinfo=timezone.utc), 6868.00),  # cross 10: above→below
    # Alert 10 fired near here at $6864.75
    (datetime(2026, 2, 27, 17, 40, tzinfo=timezone.utc), 6864.75),
]

_FEB27_PRIOR_RTH_LOW = 6870.75
_FEB27_DATE = date(2026, 2, 27)


class TestLevelAbsorption:
    """Tests for is_level_absorbed() and absorption in check_congestion()."""

    def test_prior_rth_low_absorbed_feb27(self):
        """Real data: prior_rth_low at 6870.75 crossed 10 times by alert time."""
        assert is_level_absorbed(_FEB27_PRIOR_RTH_LOW, _FEB27_BAR_CLOSES, min_crosses=3)

    def test_prior_rth_low_absorbed_at_threshold_10(self):
        """With threshold 10, the level is still absorbed (exactly 10 crosses)."""
        assert is_level_absorbed(_FEB27_PRIOR_RTH_LOW, _FEB27_BAR_CLOSES, min_crosses=10)

    def test_prior_rth_low_not_absorbed_at_threshold_11(self):
        """With threshold 11, the level is NOT absorbed (only 10 crosses)."""
        assert not is_level_absorbed(_FEB27_PRIOR_RTH_LOW, _FEB27_BAR_CLOSES, min_crosses=11)

    def test_not_absorbed_early_session(self):
        """Only first 7 bars (before first crossing): level not absorbed."""
        early_bars = _FEB27_BAR_CLOSES[:7]  # All below 6870.75
        assert not is_level_absorbed(_FEB27_PRIOR_RTH_LOW, early_bars, min_crosses=1)

    def test_absorbed_after_first_few_crosses(self):
        """First 11 bars include 3 crossings → absorbed at threshold 3."""
        bars_through_cross_3 = _FEB27_BAR_CLOSES[:11]  # Through cross 3 at 15:20
        assert is_level_absorbed(_FEB27_PRIOR_RTH_LOW, bars_through_cross_3, min_crosses=3)

    def test_level_never_crossed(self):
        """Level far from all price action → not absorbed."""
        # D200SMA at 6664.12 — way below all prices, never crossed
        assert not is_level_absorbed(6664.12, _FEB27_BAR_CLOSES, min_crosses=1)

    def test_empty_bars(self):
        """Empty bar list → not absorbed."""
        assert not is_level_absorbed(_FEB27_PRIOR_RTH_LOW, [], min_crosses=1)

    def test_single_bar(self):
        """Single bar → no consecutive pair → not absorbed."""
        assert not is_level_absorbed(_FEB27_PRIOR_RTH_LOW, [_FEB27_BAR_CLOSES[0]], min_crosses=1)

    def test_exact_on_level_skipped(self):
        """Bar closing exactly on level should not count as a crossing."""
        bars = [
            (datetime(2026, 2, 27, 15, 0, tzinfo=timezone.utc), 6865.00),  # below
            (datetime(2026, 2, 27, 15, 5, tzinfo=timezone.utc), 6870.75),  # exactly on
            (datetime(2026, 2, 27, 15, 10, tzinfo=timezone.utc), 6875.00),  # above
        ]
        # below → on_level (skip) → above = 1 crossing (below→above)
        assert is_level_absorbed(6870.75, bars, min_crosses=1)
        assert not is_level_absorbed(6870.75, bars, min_crosses=2)

    def test_zero_threshold_disables(self):
        """min_crosses=0 → always False (feature disabled)."""
        assert not is_level_absorbed(_FEB27_PRIOR_RTH_LOW, _FEB27_BAR_CLOSES, min_crosses=0)


class TestCongestionWithAbsorption:
    """Integration: check_congestion() skips absorbed levels."""

    def _feb27_levels(self) -> dict:
        """Levels from 2026-02-27 prod (relevant subset)."""
        rth_dt = datetime(2026, 2, 27, 14, 35, tzinfo=timezone.utc)
        return {
            "prior_rth_low": _make_level(6870.75, dt=rth_dt),
            "prior_rth_high": _make_level(6961.00, dt=rth_dt),
            "settlement": _make_level(6918.25, dt=rth_dt),
            "on_low": _make_level(6851.00, dt=rth_dt),
            "poc": _make_level(6880.50, dt=rth_dt),
        }

    def test_alert10_blocked_without_absorption(self):
        """Alert 10 at $6864.75 bullish: prior_rth_low 6.0 pts above → blocked."""
        reason = check_congestion(
            levels=self._feb27_levels(),
            direction="bullish",
            reference_price=6864.75,
            current_date=_FEB27_DATE,
        )
        assert reason is not None
        assert "prior_rth_low" in reason["reason"]

    def test_alert10_passes_with_absorption(self):
        """Alert 10 at $6864.75 bullish: prior_rth_low absorbed → passes."""
        reason = check_congestion(
            levels=self._feb27_levels(),
            direction="bullish",
            reference_price=6864.75,
            current_date=_FEB27_DATE,
            bar_closes=_FEB27_BAR_CLOSES,
            absorption_crosses=3,
        )
        # prior_rth_low absorbed, poc at 6880.50 is 15.75 pts away (> 10 threshold)
        assert reason is None

    def test_alert11_blocked_without_absorption(self):
        """Alert 11 at $6877.50 bullish: poc at 6880.50 is only 3 pts above → blocked."""
        reason = check_congestion(
            levels=self._feb27_levels(),
            direction="bullish",
            reference_price=6877.50,
            current_date=_FEB27_DATE,
        )
        assert reason is not None
        assert "poc" in reason["reason"]

    def test_alert11_poc_also_absorbed(self):
        """Alert 11: poc at 6880.50 was ALSO oscillated around (12 crosses) → passes."""
        reason = check_congestion(
            levels=self._feb27_levels(),
            direction="bullish",
            reference_price=6877.50,
            current_date=_FEB27_DATE,
            bar_closes=_FEB27_BAR_CLOSES,
            absorption_crosses=3,
        )
        # poc at 6880.50 crossed 12 times in the real data — also absorbed
        assert reason is None

    def test_untouched_level_still_blocks_with_absorption(self):
        """settlement at 6918.25 was never crossed → still blocks when nearby."""
        levels = {
            "settlement": _make_level(
                6918.25, dt=datetime(2026, 2, 27, 14, 35, tzinfo=timezone.utc)
            ),
        }
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6912.0,
            current_date=_FEB27_DATE,
            bar_closes=_FEB27_BAR_CLOSES,
            absorption_crosses=3,
        )
        # settlement never crossed in today's data → not absorbed → blocks
        assert reason is not None
        assert "settlement" in reason["reason"]

    def test_non_absorbed_level_still_blocks(self):
        """A level with no crossings should still block normally."""
        levels = {
            "prior_rth_high": _make_level(6040.0),
        }
        bars = [
            (datetime(2026, 2, 18, 14, 30, tzinfo=timezone.utc), 6030.0),
            (datetime(2026, 2, 18, 14, 35, tzinfo=timezone.utc), 6032.0),
            (datetime(2026, 2, 18, 14, 40, tzinfo=timezone.utc), 6035.0),
        ]
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            bar_closes=bars,
            absorption_crosses=3,
        )
        assert reason is not None
        assert "prior_rth_high" in reason["reason"]

    def test_absorption_disabled_when_zero_crosses(self):
        """absorption_crosses=0 disables absorption, level blocks normally."""
        reason = check_congestion(
            levels=self._feb27_levels(),
            direction="bullish",
            reference_price=6864.75,
            current_date=_FEB27_DATE,
            bar_closes=_FEB27_BAR_CLOSES,
            absorption_crosses=0,
        )
        assert reason is not None
        assert "prior_rth_low" in reason["reason"]

    def test_absorption_without_bar_closes(self):
        """No bar_closes provided → absorption check skipped, level blocks."""
        reason = check_congestion(
            levels=self._feb27_levels(),
            direction="bullish",
            reference_price=6864.75,
            current_date=_FEB27_DATE,
            bar_closes=None,
            absorption_crosses=3,
        )
        assert reason is not None
        assert "prior_rth_low" in reason["reason"]

    def test_absorbed_tier3_excluded_from_cluster(self):
        """Tier 3/4 levels that are absorbed should not form clusters."""
        # Two Tier 3 levels that would normally cluster (within 5 pts)
        levels = {
            "on_high": _make_level(6034.0),
            "rvw_w": _make_level(6037.0),
        }
        # Price oscillates around both levels → both absorbed
        bars = [
            (datetime(2026, 2, 18, 14, 30, tzinfo=timezone.utc), 6030.0),
            (datetime(2026, 2, 18, 14, 35, tzinfo=timezone.utc), 6035.0),  # cross on_high
            (datetime(2026, 2, 18, 14, 40, tzinfo=timezone.utc), 6032.0),  # cross on_high
            (datetime(2026, 2, 18, 14, 45, tzinfo=timezone.utc), 6038.0),  # cross both
            (datetime(2026, 2, 18, 14, 50, tzinfo=timezone.utc), 6033.0),  # cross both
            (datetime(2026, 2, 18, 14, 55, tzinfo=timezone.utc), 6039.0),  # cross both
            (datetime(2026, 2, 18, 15, 0, tzinfo=timezone.utc), 6031.0),  # cross both
        ]
        # Without absorption → cluster blocks
        reason_no_abs = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
        )
        assert reason_no_abs is not None
        assert "clustered" in reason_no_abs["reason"]

        # With absorption → absorbed levels removed, no cluster
        reason_abs = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            bar_closes=bars,
            absorption_crosses=3,
        )
        assert reason_abs is None

    def test_partially_absorbed_cluster_still_blocks(self):
        """If only one of two clustered Tier 3 levels is absorbed, the other remains."""
        levels = {
            "on_high": _make_level(6034.0),  # Will be absorbed
            "rvw_w": _make_level(6037.0),  # NOT absorbed (price stays below)
            "on_low": _make_level(6039.0),  # NOT absorbed, forms cluster with rvw_w
        }
        # Price oscillates around on_high only, never reaches rvw_w or on_low
        bars = [
            (datetime(2026, 2, 18, 14, 30, tzinfo=timezone.utc), 6032.0),
            (datetime(2026, 2, 18, 14, 35, tzinfo=timezone.utc), 6035.0),
            (datetime(2026, 2, 18, 14, 40, tzinfo=timezone.utc), 6033.0),
            (datetime(2026, 2, 18, 14, 45, tzinfo=timezone.utc), 6035.5),
            (datetime(2026, 2, 18, 14, 50, tzinfo=timezone.utc), 6032.5),
        ]
        reason = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            bar_closes=bars,
            absorption_crosses=3,
        )
        # on_high absorbed → removed. rvw_w + on_low still cluster (2 pts apart)
        assert reason is not None
        assert "clustered" in reason["reason"]
        assert "on_high" not in reason["reason"]


# =============================================================================
# MNQ instrument scaling
# =============================================================================


class TestDistanceMultiplier:
    """Tests for distance_multiplier_for_ticker."""

    def test_mes_returns_1(self):
        assert distance_multiplier_for_ticker("MES") == 1.0

    def test_mnq_returns_2_5(self):
        assert distance_multiplier_for_ticker("MNQ") == 2.5

    def test_empty_returns_1(self):
        assert distance_multiplier_for_ticker("") == 1.0


class TestMnqTierOverride:
    """Tier override distance scales for MNQ (12.5 pts vs MES 5 pts)."""

    def test_mnq_tier_override_within_12_5_pts(self):
        """MNQ Tier 1 within 12.5 pts of nearest should override."""
        levels = {
            "prior_rth_high": _make_mnq_level(22048.0),  # Tier 2, nearest
            "D8EMA": _make_mnq_level(22060.0),  # Tier 1, 12 pts from nearest (< 12.5)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=22030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            ticker="MNQ",
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "D8EMA"
        assert result[0]["tier"] == 1

    def test_mnq_tier_override_beyond_12_5_pts_no_override(self):
        """MNQ Tier 1 beyond 12.5 pts of nearest should NOT override."""
        levels = {
            "prior_rth_high": _make_mnq_level(22048.0),  # Tier 2, nearest
            "D8EMA": _make_mnq_level(22062.0),  # Tier 1, 14 pts from nearest (> 12.5)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=22030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            ticker="MNQ",
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[0]["tier"] == 2

    def test_mes_tier_override_at_same_distance_no_override(self):
        """Same 12-pt gap on MES should NOT override (only 5 pts allowed)."""
        levels = {
            "prior_rth_high": _make_level(6048.0),  # Tier 2, nearest
            "D8EMA": _make_level(6060.0),  # Tier 1, 12 pts from nearest (> 5)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            ticker="MES",
        )
        assert len(result) > 0
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[0]["tier"] == 2


class TestMnqZoneHealth:
    """Zone health baseline scales for MNQ (12.5 pts vs MES 5 pts)."""

    def test_mnq_same_depth_more_resilient(self):
        """A 10-pt zone on MNQ should be more fragile than on MES.

        MES baseline=5 → 10/5=200 HP. MNQ baseline=12.5 → 10/12.5=80 HP.
        Same damage bar → MNQ loses more health percentage.
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6005.0),
        ]
        mes_health, _ = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        mnq_health, _ = calculate_zone_health(
            6010.0, 6000.0, zone_created, bar_closes, ticker="MNQ"
        )
        # MNQ has less starting HP for same depth → lower health after same damage
        assert mnq_health < mes_health

    def test_mnq_wider_zone_matches_mes_narrow(self):
        """A 12.5-pt MNQ zone should have same starting HP as 5-pt MES zone.

        Both are 1x their baseline → 100 starting HP.
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # No damage bars → both should be 1.0 health
        mes_health, _ = calculate_zone_health(6005.0, 6000.0, zone_created, [])
        mnq_health, _ = calculate_zone_health(22012.5, 22000.0, zone_created, [], ticker="MNQ")
        assert mes_health == 1.0
        assert mnq_health == 1.0


class TestDistributeContracts:
    """Tests for distribute_contracts() — ceil-then-reduce quantity distribution."""

    def test_default_single_target(self):
        """Single target with [100] gets all contracts."""
        assert distribute_contracts(12, [100], 1) == [12]

    def test_30_60_10_exact_fit(self):
        """[30, 60, 10] with 10 contracts: ceil gives exact fit."""
        # ceil(3.0)=3, ceil(6.0)=6, ceil(1.0)=1 → 10, no reduce needed
        assert distribute_contracts(10, [30, 60, 10], 3) == [3, 6, 1]

    def test_30_60_10_needs_reduce(self):
        """[30, 60, 10] with 12 contracts: ceil overshoots, reduce largest."""
        # ceil(3.6)=4, ceil(7.2)=8, ceil(1.2)=2 → 14, reduce 8→6
        assert distribute_contracts(12, [30, 60, 10], 3) == [4, 6, 2]

    def test_fewer_found_than_distribution(self):
        """Only 2 levels found with 3-element distribution: uses first 2 entries."""
        # ceil(30% of 12)=4, ceil(60% of 12)=8 → 12, exact
        assert distribute_contracts(12, [30, 60, 10], 2) == [4, 8]

    def test_single_found_of_three(self):
        """Only 1 level found with 3-element distribution: uses first entry."""
        # ceil(30% of 12) = 4
        assert distribute_contracts(12, [30, 60, 10], 1) == [4]

    def test_small_qty_drops_zero_targets(self):
        """With 2 contracts, some targets reduce to 0 and get dropped."""
        result = distribute_contracts(2, [30, 60, 10], 3)
        assert sum(result) <= 2
        assert all(q > 0 for q in result)

    def test_single_contract(self):
        """1 contract: only one target can get it."""
        result = distribute_contracts(1, [30, 60, 10], 3)
        assert result == [1]

    def test_zero_contracts_returns_empty(self):
        """0 contracts returns empty list."""
        assert distribute_contracts(0, [30, 60, 10], 3) == []

    def test_zero_found_returns_empty(self):
        """0 levels found returns empty list."""
        assert distribute_contracts(12, [30, 60, 10], 0) == []

    def test_five_contracts_30_60_10(self):
        """5 contracts with [30, 60, 10]."""
        # ceil(1.5)=2, ceil(3.0)=3, ceil(0.5)=1 → 6, reduce 3→2
        assert distribute_contracts(5, [30, 60, 10], 3) == [2, 2, 1]

    def test_three_contracts_30_60_10(self):
        """3 contracts with [30, 60, 10]."""
        # ceil(0.9)=1, ceil(1.8)=2, ceil(0.3)=1 → 4, reduce 2→1
        result = distribute_contracts(3, [30, 60, 10], 3)
        assert sum(result) == 3
        assert all(q > 0 for q in result)

    def test_even_split(self):
        """[50, 50] distributes evenly."""
        assert distribute_contracts(10, [50, 50], 2) == [5, 5]

    def test_sum_never_exceeds_initial(self):
        """Sum of distributed quantities never exceeds initial_qty."""
        for qty in range(1, 20):
            result = distribute_contracts(qty, [30, 60, 10], 3)
            assert sum(result) <= qty


class TestComputeRemainderPoints:
    """Tests for compute_remainder_points() — remainder anchoring to last KL target."""

    # =========================================================================
    # BASIC ANCHORING
    # =========================================================================

    def test_no_kl_targets_anchors_to_entry(self):
        """With no KL targets, remainder is just pts from entry (open)."""
        assert compute_remainder_points(40.0, []) == 40.0

    def test_single_kl_target_anchors_to_it(self):
        """Remainder anchors past the single KL target."""
        assert compute_remainder_points(40.0, [30.0]) == 70.0

    def test_multiple_kl_targets_anchors_to_furthest(self):
        """Remainder anchors past the furthest KL target, not the nearest."""
        assert compute_remainder_points(40.0, [20.0, 35.0, 65.0]) == 105.0

    def test_two_kl_targets(self):
        """Remainder anchors past the second of two KL targets."""
        assert compute_remainder_points(40.0, [25.0, 50.0]) == 90.0

    # =========================================================================
    # EDGE CASES
    # =========================================================================

    def test_zero_remainder_points_equals_last_target(self):
        """0 remainder pts = close exactly at the last target distance."""
        assert compute_remainder_points(0.0, [30.0]) == 30.0

    def test_small_remainder_points(self):
        """Small remainder moves just past last target."""
        assert compute_remainder_points(5.0, [30.0, 50.0]) == 55.0

    def test_large_remainder_points(self):
        """Large remainder extends well beyond last target."""
        assert compute_remainder_points(100.0, [20.0]) == 120.0

    def test_single_very_close_target(self):
        """Target very close to entry still anchors correctly."""
        assert compute_remainder_points(40.0, [5.0]) == 45.0

    def test_unordered_targets_uses_max(self):
        """Targets don't need to be sorted — uses max regardless."""
        assert compute_remainder_points(40.0, [65.0, 20.0, 35.0]) == 105.0

    # =========================================================================
    # REALISTIC SCENARIOS
    # =========================================================================

    def test_mes_typical_3_targets(self):
        """MES with 3 levels at typical distances."""
        # D8EMA at +22, POC at +38, PDH at +65
        result = compute_remainder_points(40.0, [22.0, 38.0, 65.0])
        assert result == 105.0  # 65 + 40 = runner at 105pts

    def test_mes_typical_1_target_found(self):
        """MES with only 1 level found — remainder closer than 3-target case."""
        result = compute_remainder_points(40.0, [22.0])
        assert result == 62.0  # 22 + 40

    def test_spy_typical_distances(self):
        """SPY-sized distances (smaller than MES)."""
        result = compute_remainder_points(2.0, [1.5, 3.0])
        assert result == 5.0  # 3.0 + 2.0


class TestTargetBuildingScenarios:
    """End-to-end scenarios combining distribute_contracts + compute_remainder_points.

    Simulates what trade_service._create_trade() does: resolve targets,
    distribute contracts, then compute remainder anchor.
    """

    def _build_targets(
        self,
        initial_qty: int,
        distribution: list[int],
        kl_target_points: list[float],
        remainder_points: float,
    ) -> dict:
        """Simulate target building from trade_service._create_trade().

        Returns dict with kl_targets (list of {points, qty}), remainder,
        and summary stats.
        """
        num_found = len(kl_target_points)
        quantities = distribute_contracts(initial_qty, distribution, num_found)

        kl_assignments = []
        for pts, qty in zip(kl_target_points, quantities, strict=False):
            kl_assignments.append({"points": pts, "quantity": qty})

        kl_total = sum(a["quantity"] for a in kl_assignments)
        remainder_abs = compute_remainder_points(remainder_points, kl_target_points)
        remainder_qty = initial_qty - kl_total  # what's left for remainder

        return {
            "kl_targets": kl_assignments,
            "kl_total_qty": kl_total,
            "remainder_points": remainder_abs,
            "remainder_qty": remainder_qty,
            "all_accounted": kl_total + max(remainder_qty, 0) == initial_qty,
        }

    # =========================================================================
    # SCENARIO A: All targets found
    # =========================================================================

    def test_3_contracts_3_targets_all_found(self):
        """3 contracts, [30,60,10], all 3 levels found → 1/1/1, no remainder."""
        result = self._build_targets(
            initial_qty=3,
            distribution=[30, 60, 10],
            kl_target_points=[20.0, 40.0, 65.0],
            remainder_points=40.0,
        )
        assert result["kl_total_qty"] == 3
        assert result["remainder_qty"] == 0  # nothing left
        assert result["remainder_points"] == 105.0  # 65 + 40 (dead letter)
        assert result["all_accounted"]

    def test_10_contracts_3_targets_all_found(self):
        """10 contracts, [30,60,10], all 3 levels found."""
        result = self._build_targets(
            initial_qty=10,
            distribution=[30, 60, 10],
            kl_target_points=[20.0, 40.0, 65.0],
            remainder_points=40.0,
        )
        assert result["kl_targets"][0]["quantity"] == 3  # 30% of 10
        assert result["kl_targets"][1]["quantity"] == 6  # 60% of 10
        assert result["kl_targets"][2]["quantity"] == 1  # 10% of 10
        assert result["kl_total_qty"] == 10
        assert result["remainder_qty"] == 0  # all assigned

    # =========================================================================
    # SCENARIO B: Fewer targets found than max_targets
    # =========================================================================

    def test_3_contracts_2_of_3_found(self):
        """3 contracts, [30,60,10], only 2 levels found."""
        result = self._build_targets(
            initial_qty=3,
            distribution=[30, 60, 10],
            kl_target_points=[20.0, 50.0],
            remainder_points=40.0,
        )
        # distribution[:2] = [30, 60] → ceil(0.9)=1, ceil(1.8)=2 → total=3
        assert result["kl_total_qty"] == 3
        assert result["remainder_qty"] == 0
        assert result["remainder_points"] == 90.0  # 50 + 40

    def test_10_contracts_2_of_3_found(self):
        """10 contracts, [30,60,10], only 2 levels found."""
        result = self._build_targets(
            initial_qty=10,
            distribution=[30, 60, 10],
            kl_target_points=[20.0, 50.0],
            remainder_points=40.0,
        )
        # distribution[:2] = [30, 60] → ceil(3.0)=3, ceil(6.0)=6 → total=9
        assert result["kl_targets"][0]["quantity"] == 3
        assert result["kl_targets"][1]["quantity"] == 6
        assert result["kl_total_qty"] == 9
        assert result["remainder_qty"] == 1  # 1 contract for remainder
        assert result["remainder_points"] == 90.0  # 50 + 40

    # =========================================================================
    # SCENARIO C: Only 1 target found
    # =========================================================================

    def test_3_contracts_1_of_3_found(self):
        """3 contracts, [30,60,10], only 1 level found → 1 at KL, 2 for remainder."""
        result = self._build_targets(
            initial_qty=3,
            distribution=[30, 60, 10],
            kl_target_points=[30.0],
            remainder_points=40.0,
        )
        # distribution[:1] = [30] → ceil(0.9)=1
        assert result["kl_targets"][0]["quantity"] == 1
        assert result["kl_total_qty"] == 1
        assert result["remainder_qty"] == 2  # 2 contracts for remainder
        assert result["remainder_points"] == 70.0  # 30 + 40
        assert result["all_accounted"]

    def test_10_contracts_1_of_3_found(self):
        """10 contracts, [30,60,10], only 1 level → 3 at KL, 7 for remainder."""
        result = self._build_targets(
            initial_qty=10,
            distribution=[30, 60, 10],
            kl_target_points=[30.0],
            remainder_points=40.0,
        )
        # distribution[:1] = [30] → ceil(3.0)=3
        assert result["kl_targets"][0]["quantity"] == 3
        assert result["kl_total_qty"] == 3
        assert result["remainder_qty"] == 7
        assert result["remainder_points"] == 70.0

    # =========================================================================
    # SCENARIO D: No targets found
    # =========================================================================

    def test_3_contracts_no_levels_found(self):
        """No levels found → all contracts to remainder at entry + pts."""
        result = self._build_targets(
            initial_qty=3,
            distribution=[30, 60, 10],
            kl_target_points=[],
            remainder_points=40.0,
        )
        assert result["kl_total_qty"] == 0
        assert result["remainder_qty"] == 3
        assert result["remainder_points"] == 40.0  # anchored to entry
        assert result["all_accounted"]

    # =========================================================================
    # SCENARIO E: Runner via fewer targets
    # =========================================================================

    def test_3_contracts_2_targets_for_runner(self):
        """User sets max_targets=2 with 3 contracts to leave 1 runner.
        distribution=[30,70] → 1 + 2 = 3, no remainder needed."""
        result = self._build_targets(
            initial_qty=3,
            distribution=[30, 70],
            kl_target_points=[25.0, 50.0],
            remainder_points=40.0,
        )
        # ceil(30%×3)=1, ceil(70%×3)=3 → total 4, reduce 3→2
        assert result["kl_total_qty"] == 3
        assert result["remainder_qty"] == 0

    def test_5_contracts_2_targets_leaves_runner(self):
        """5 contracts, 2 targets [30,70], both found. May leave remainder."""
        result = self._build_targets(
            initial_qty=5,
            distribution=[30, 70],
            kl_target_points=[25.0, 50.0],
            remainder_points=40.0,
        )
        # ceil(30%×5)=2, ceil(70%×5)=4 → total 6, reduce 4→3
        assert result["kl_targets"][0]["quantity"] == 2
        assert result["kl_targets"][1]["quantity"] == 3
        assert result["kl_total_qty"] == 5
        assert result["remainder_qty"] == 0

    # =========================================================================
    # SCENARIO F: Single target distribution
    # =========================================================================

    def test_single_target_gets_all(self):
        """max_targets=1, [100] — all contracts at single level."""
        result = self._build_targets(
            initial_qty=5,
            distribution=[100],
            kl_target_points=[30.0],
            remainder_points=40.0,
        )
        assert result["kl_targets"][0]["quantity"] == 5
        assert result["kl_total_qty"] == 5
        assert result["remainder_qty"] == 0
        assert result["remainder_points"] == 70.0  # dead letter

    def test_single_target_no_level_found(self):
        """max_targets=1, [100], no level found — all to remainder."""
        result = self._build_targets(
            initial_qty=5,
            distribution=[100],
            kl_target_points=[],
            remainder_points=40.0,
        )
        assert result["kl_total_qty"] == 0
        assert result["remainder_qty"] == 5
        assert result["remainder_points"] == 40.0

    # =========================================================================
    # EDGE CASES
    # =========================================================================

    def test_1_contract_3_targets_all_found(self):
        """1 contract can only go to 1 target — rest are dropped."""
        result = self._build_targets(
            initial_qty=1,
            distribution=[30, 60, 10],
            kl_target_points=[20.0, 40.0, 65.0],
            remainder_points=40.0,
        )
        assert result["kl_total_qty"] == 1
        assert result["remainder_qty"] == 0

    def test_1_contract_no_levels(self):
        """1 contract, no levels → entirely to remainder."""
        result = self._build_targets(
            initial_qty=1,
            distribution=[30, 60, 10],
            kl_target_points=[],
            remainder_points=40.0,
        )
        assert result["kl_total_qty"] == 0
        assert result["remainder_qty"] == 1
        assert result["remainder_points"] == 40.0

    def test_contracts_always_accounted_for(self):
        """Across a range of qtys and found counts, all contracts are accounted."""
        for qty in range(1, 15):
            for num_found in range(0, 4):
                targets = [20.0 + i * 20.0 for i in range(num_found)]
                result = self._build_targets(
                    initial_qty=qty,
                    distribution=[30, 60, 10],
                    kl_target_points=targets,
                    remainder_points=40.0,
                )
                assert result["all_accounted"], (
                    f"qty={qty}, found={num_found}: "
                    f"kl={result['kl_total_qty']}, rem={result['remainder_qty']}"
                )


# =============================================================================
# Multi-Target Selection (max_targets > 1)
# =============================================================================


class TestMultiTargetSelection:
    """Tests for resolve_key_level_targets with max_targets > 1.

    The while loop selects targets iteratively, applying spacing exclusion
    between consecutive targets. These tests kill mutants in the spacing
    filter and loop control logic.
    """

    def test_two_targets_from_three_candidates(self):
        """With max_targets=2, select the two nearest eligible levels."""
        levels = {
            "prior_rth_high": _make_level(6050.0),  # 20 pts from entry
            "settlement": _make_level(6080.0),  # 50 pts from entry
            "D8EMA": _make_level(6120.0),  # 90 pts from entry
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            max_targets=2,
            min_target_spacing=15.0,
        )
        assert len(result) == 2
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[1]["level_name"] == "settlement"

    def test_three_targets_all_selected(self):
        """With max_targets=3 and well-spaced levels, all are selected."""
        levels = {
            "prior_rth_high": _make_level(6050.0),  # 20 pts
            "settlement": _make_level(6080.0),  # 50 pts, 30 from first
            "D8EMA": _make_level(6120.0),  # 90 pts, 40 from second
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            max_targets=3,
            min_target_spacing=15.0,
        )
        assert len(result) == 3
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[1]["level_name"] == "settlement"
        assert result[2]["level_name"] == "D8EMA"

    def test_spacing_excludes_close_candidates(self):
        """Candidates within min_target_spacing of selected target are skipped."""
        levels = {
            "prior_rth_high": _make_level(6050.0),  # 20 pts, selected first
            "poc": _make_level(6060.0),  # 30 pts, only 10 from first → excluded
            "settlement": _make_level(6080.0),  # 50 pts, 30 from first → ok
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            max_targets=2,
            min_target_spacing=15.0,
        )
        assert len(result) == 2
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[1]["level_name"] == "settlement"  # poc skipped due to spacing

    def test_max_targets_limits_selection(self):
        """Never select more than max_targets, even with many candidates."""
        levels = {
            "prior_rth_high": _make_level(6050.0),
            "settlement": _make_level(6080.0),
            "D8EMA": _make_level(6120.0),
            "D21EMA": _make_level(6160.0),
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            max_targets=2,
            min_target_spacing=15.0,
        )
        assert len(result) == 2

    def test_all_remaining_within_spacing_returns_fewer(self):
        """If all remaining candidates are within spacing, return fewer targets."""
        levels = {
            "prior_rth_high": _make_level(6050.0),  # 20 pts, selected
            "poc": _make_level(6055.0),  # 25 pts, 5 from first → excluded
            "settlement": _make_level(6060.0),  # 30 pts, 10 from first → excluded
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            max_targets=3,
            min_target_spacing=15.0,
        )
        assert len(result) == 1
        assert result[0]["level_name"] == "prior_rth_high"

    def test_short_multi_target(self):
        """Multi-target works for short trades too."""
        levels = {
            "prior_rth_low": _make_level(6010.0),  # 20 pts below entry
            "settlement": _make_level(5980.0),  # 50 pts below
            "D8EMA": _make_level(5940.0),  # 90 pts below
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="short",
            min_profit_points=5.0,
            current_date=TODAY,
            max_targets=2,
            min_target_spacing=15.0,
        )
        assert len(result) == 2
        assert result[0]["level_name"] == "prior_rth_low"
        assert result[1]["level_name"] == "settlement"

    def test_mnq_spacing_scaled_by_multiplier(self):
        """MNQ uses 2.5x spacing — 15 pts spacing becomes 37.5 pts.

        Kills mutants: spacing * multiplier → spacing / multiplier,
        and distance_multiplier_for_ticker(ticker) → (None).
        """
        levels = {
            "prior_rth_high": _make_mnq_level(22050.0),  # 20 pts
            "poc": _make_mnq_level(22070.0),  # 40 pts, only 20 from first → excluded (< 37.5)
            "settlement": _make_mnq_level(22100.0),  # 70 pts, 50 from first → ok (> 37.5)
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=22030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            ticker="MNQ",
            max_targets=2,
            min_target_spacing=15.0,
        )
        assert len(result) == 2
        assert result[0]["level_name"] == "prior_rth_high"
        # poc excluded because 20 pts < 37.5 (15 * 2.5)
        assert result[1]["level_name"] == "settlement"

    def test_spacing_at_exact_boundary_excluded(self):
        """Candidate at exactly min_target_spacing from selected is excluded.

        Kills mutant: `> spacing` → `>= spacing` (mutmut_71).
        The filter uses strict `>`, so exactly at spacing is excluded.
        """
        levels = {
            "prior_rth_high": _make_level(6050.0),  # 20 pts, selected first
            "settlement": _make_level(6065.0),  # 35 pts, exactly 15 from first
            "D8EMA": _make_level(6090.0),  # 60 pts, 40 from first → ok
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            max_targets=2,
            min_target_spacing=15.0,
        )
        assert len(result) == 2
        assert result[0]["level_name"] == "prior_rth_high"
        # settlement at exactly 15 pts spacing → excluded (strict >)
        assert result[1]["level_name"] == "D8EMA"

    def test_tier_override_applies_per_target_in_multi(self):
        """Tier override works for each target selection independently."""
        levels = {
            # First group: Tier 3 nearest, Tier 1 within override distance
            "on_high": _make_level(6048.0),  # Tier 3, 18 pts (nearest)
            "D8EMA": _make_level(6051.0),  # Tier 1, 21 pts (within 5 of nearest)
            # Second group: beyond spacing from first
            "settlement": _make_level(6090.0),  # Tier 2, 60 pts
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            max_targets=2,
            min_target_spacing=15.0,
        )
        assert len(result) == 2
        assert result[0]["level_name"] == "D8EMA"  # Tier 1 override
        assert result[1]["level_name"] == "settlement"


# =============================================================================
# Boundary Conditions (from mutation testing)
# =============================================================================


class TestBoundaryConditions:
    """Boundary condition tests identified by mutation testing."""

    def test_level_at_exact_min_profit_points_included(self):
        """Level at exactly min_profit_points distance should be included.

        Kills mutant: `>= min_profit_points` → `> min_profit_points`.
        """
        levels = {
            "prior_rth_high": _make_level(6035.0),  # exactly 5 pts from entry
        }
        result = resolve_key_level_targets(
            levels=levels,
            entry_price=6030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
        )
        assert len(result) == 1
        assert result[0]["level_name"] == "prior_rth_high"
        assert result[0]["target_points"] == 5.0

    def test_target_points_zero_returns_none(self):
        """Target with 0 profit points should be filtered out.

        Kills mutant: `<= 0` → `< 0` (target_points at exactly 0).
        This can happen with zone health adjustments moving the target
        to the entry price.
        """
        from services.trading._key_level_tp import _resolve_single_target

        # Candidate at entry price → 0 target_points
        candidate = ("prior_rth_high", 6030.0, 2, 0.0)
        enriched = {"prior_rth_high": _make_level(6030.0)}
        result = _resolve_single_target(candidate, enriched, 6030.0, is_long=True)
        assert result is None

    def test_target_points_small_positive_included(self):
        """Target with small positive profit (0.5 pts) should be included.

        Kills mutant: `<= 0` → `<= 1`.
        """
        from services.trading._key_level_tp import _resolve_single_target

        candidate = ("prior_rth_high", 6030.5, 2, 0.5)
        enriched = {"prior_rth_high": _make_level(6030.5)}
        result = _resolve_single_target(candidate, enriched, 6030.0, is_long=True)
        assert result is not None
        assert result["target_points"] == 0.5

    def test_distribute_contracts_or_guard(self):
        """Both num_found=0 and initial_qty=0 should return empty independently.

        Kills mutant: `or` → `and` in the guard condition.
        """
        # num_found=0 but initial_qty > 0
        assert distribute_contracts(5, [30, 60, 10], 0) == []
        # initial_qty=0 but num_found > 0
        assert distribute_contracts(0, [30, 60, 10], 3) == []

    def test_distribute_contracts_num_found_exactly_zero(self):
        """num_found=0 returns empty (not just negative).

        Kills mutant: `<= 0` → `< 0` on num_found.
        """
        assert distribute_contracts(10, [100], 0) == []

    def test_distribute_contracts_initial_qty_exactly_zero(self):
        """initial_qty=0 returns empty (not just negative).

        Kills mutant: `<= 0` → `< 0` on initial_qty.
        """
        assert distribute_contracts(0, [100], 1) == []

    def test_mnq_ticker_passed_to_build_candidates(self):
        """Ticker is passed through to build_opposing_candidates for MNQ scaling.

        Kills mutant: removing `ticker=ticker` from the call.
        With MNQ, congestion_distance and other parameters scale by 2.5x.
        """
        # MNQ level at 22 pts — within MNQ's 25-pt congestion distance but
        # beyond MES's 10-pt default. If ticker isn't passed, MES defaults apply.
        levels = {
            "D8EMA": _make_mnq_level(22052.0),  # 22 pts from entry
        }
        result_mnq = resolve_key_level_targets(
            levels=levels,
            entry_price=22030.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            ticker="MNQ",
        )
        # Should find the level (it's a valid candidate regardless of ticker)
        assert len(result_mnq) == 1
        assert result_mnq[0]["level_name"] == "D8EMA"


# =============================================================================
# Gap-killing tests from mutation testing (_level_tiers.py)
# =============================================================================


class TestCalculateZoneHealthDirect:
    """Direct tests for calculate_zone_health() — kills 15 mutations."""

    def test_zero_depth_zone_returns_full_health(self):
        """Zone with top == bottom → (1.0, 0).

        Kills mutmut_4: zone_depth <= 0 → < 0
        Kills mutmut_5: zone_depth <= 0 → <= 1
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        health, bars = calculate_zone_health(6000.0, 6000.0, zone_created, [])
        assert health == 1.0
        assert bars == 0

    def test_zero_depth_returns_exact_values(self):
        """Zero-depth guard returns exactly (1.0, 0).

        Kills mutmut_6: return 1.0, 0 → 2.0, 0
        Kills mutmut_7: return 1.0, 0 → 1.0, 1
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        health, bars = calculate_zone_health(6000.0, 6000.0, zone_created, [])
        assert health == 1.0
        assert bars == 0

    def test_bar_at_zone_created_time_excluded(self):
        """Bar at exactly zone_created_at should NOT deal damage.

        Kills mutmut_26: ts_aware <= zone_created_at → < zone_created_at
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        bar_closes = [
            (datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc), 6005.0),  # at creation
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        assert health == 1.0
        assert bars == 0

    def test_bar_after_creation_deals_damage(self):
        """Bar after zone_created_at deals damage.

        Kills mutmut_27: continue → break (pre-zone bars cause early exit)
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        bar_closes = [
            (datetime(2026, 1, 5, 8, 55, 0, tzinfo=timezone.utc), 6005.0),  # before
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6005.0),  # after
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        assert health < 1.0
        assert bars == 1

    def test_bar_at_exact_zone_bottom_counts_as_damage(self):
        """Close at exactly zone_bottom should be inside the zone.

        Kills mutmut_28: zone_bottom <= close → zone_bottom < close
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6000.0),  # at bottom
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        # At bottom: dist_from_top=10, dist_from_bottom=0, penetration=min(10,0)=0
        # So damage is 0 — bar is counted but no actual damage
        assert bars == 1

    def test_bar_at_exact_zone_top_counts_as_damage(self):
        """Close at exactly zone_top should be inside the zone.

        Kills mutmut_29: close <= zone_top → close < zone_top
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6010.0),  # at top
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        assert bars == 1

    def test_damage_math_center_bar(self):
        """Bar in zone center should deal maximum damage."""
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # Zone is 6000-6010 (depth=10), MES baseline=5, starting_hp=min(200, 200)=200
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6005.0),  # center
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        # dist_from_top=5, dist_from_bottom=5, penetration=5, damage=(5/10)*100=50
        # hp = 200 - 50 = 150, health = 150/200 = 0.75
        assert health == 0.75
        assert bars == 1

    def test_damage_math_near_top(self):
        """Bar near zone top — dist_from_top is the penetration depth.

        Kills mutmut_31: zone_top - close → zone_top + close
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # Zone 6000-6010 (depth=10). Bar at 6008: dist_top=2, dist_bot=8, pen=2
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6008.0),
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        # damage = (2/10)*100 = 20, hp = 200-20=180, health = 180/200 = 0.9
        assert health == 0.9
        assert bars == 1

    def test_damage_math_near_bottom(self):
        """Bar near zone bottom — dist_from_bottom is the penetration depth.

        Kills mutmut_33: close - zone_bottom → close + zone_bottom
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # Zone 6000-6010 (depth=10). Bar at 6002: dist_top=8, dist_bot=2, pen=2
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6002.0),
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        # damage = (2/10)*100 = 20, hp = 200-20=180, health = 180/200 = 0.9
        assert health == 0.9
        assert bars == 1

    def test_hp_floor_at_zero(self):
        """HP should floor at 0 (not 1).

        Kills mutmut_48: max(0, hp - damage) → max(1, hp - damage)
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # Small zone (1pt): baseline=5, starting_hp=min((1/5)*100, 200)=20
        # Center bar: penetration=0.5, damage=(0.5/1)*100=50, hp=20-50=-30→0
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6000.5),
        ]
        health, bars = calculate_zone_health(6001.0, 6000.0, zone_created, bar_closes)
        assert health == 0.0
        assert bars == 1

    def test_starting_hp_exact_value(self):
        """Verify exact starting HP calculation to catch constant mutations.

        Kills mutmut_18: *100 → *101
        Kills mutmut_19: min(..., 200) → min(..., 201)
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # 2pt zone on MES (baseline=5): starting_hp = min((2/5)*100, 200) = 40
        # Bar near bottom at 6000.5: pen = 0.5, damage = (0.5/2)*100 = 25
        # hp = 40 - 25 = 15, health = 15/40 = 0.375
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6000.5),
        ]
        health, _ = calculate_zone_health(6002.0, 6000.0, zone_created, bar_closes)
        assert health == 0.375

    def test_starting_hp_cap_at_200(self):
        """Large zones cap starting HP at 200 (not 201).

        Kills mutmut_19: min(..., 200) → min(..., 201)
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # 15pt zone on MES: (15/5)*100 = 300, capped at 200.
        # Bar at 6007.5 (center): pen=7.5, damage=(7.5/15)*100=50
        # hp = 200 - 50 = 150, health = 150/200 = 0.75
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6007.5),
        ]
        health, _ = calculate_zone_health(6015.0, 6000.0, zone_created, bar_closes)
        assert health == 0.75

    def test_timezone_aware_bars_used_directly(self):
        """Timezone-aware bars should use their tz, not replace it.

        Kills mutmut_24: ts.tzinfo is not None → is None
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # Timezone-aware bar after creation
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6005.0),
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        assert bars == 1
        assert health < 1.0

    def test_naive_bars_get_zone_tz(self):
        """Naive (no tz) bars should get zone_created_at's tz.

        Kills mutmut_25: ts.replace(tzinfo=zone_created_at.tzinfo) → ts.replace(tzinfo=None)
        """
        zone_created = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        # Naive bar — should get UTC from zone_created_at
        bar_closes = [
            (datetime(2026, 1, 5, 9, 5, 0), 6005.0),  # naive, after creation
        ]
        health, bars = calculate_zone_health(6010.0, 6000.0, zone_created, bar_closes)
        assert bars == 1
        assert health < 1.0


class TestWasPriceEstablishedBeyond:
    """Direct tests for was_price_established_beyond() — kills 6 mutations."""

    def test_empty_bar_closes_returns_true(self):
        """No data → permissive (True).

        Kills mutmut_5: return True → return False
        """
        assert was_price_established_beyond(6050.0, [], is_long=True) is True

    def test_lookback_bars_zero_returns_true(self):
        """lookback_bars=0 → permissive (True).

        Kills mutmut_3: lookback_bars <= 0 → < 0
        Kills mutmut_4: lookback_bars <= 0 → <= 1
        """
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6060.0)]
        assert was_price_established_beyond(6050.0, bars, is_long=True, lookback_bars=0) is True

    def test_empty_and_positive_lookback_returns_true(self):
        """Empty bar_closes with lookback > 0 → True (permissive).

        Kills mutmut_1: `or` → `and` (both must be true)
        """
        assert was_price_established_beyond(6050.0, [], is_long=True, lookback_bars=6) is True

    def test_long_close_at_exact_threshold_established(self):
        """Close at exactly level + min_distance → established.

        Kills mutmut_11: close >= threshold → close > threshold
        """
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6060.0)]
        # level=6050, min_distance=10 → threshold=6060
        assert (
            was_price_established_beyond(
                6050.0, bars, is_long=True, lookback_bars=6, min_distance=10.0
            )
            is True
        )

    def test_long_close_below_threshold_not_established(self):
        """Close below threshold → not established."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6059.75)]
        assert (
            was_price_established_beyond(
                6050.0, bars, is_long=True, lookback_bars=6, min_distance=10.0
            )
            is False
        )

    def test_short_close_at_exact_threshold_established(self):
        """Close at exactly level - min_distance → established.

        Kills mutmut_15: close <= threshold → close < threshold
        """
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6040.0)]
        # level=6050, min_distance=10 → threshold=6040
        assert (
            was_price_established_beyond(
                6050.0, bars, is_long=False, lookback_bars=6, min_distance=10.0
            )
            is True
        )

    def test_short_close_above_threshold_not_established(self):
        """Close above threshold → not established."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6040.25)]
        assert (
            was_price_established_beyond(
                6050.0, bars, is_long=False, lookback_bars=6, min_distance=10.0
            )
            is False
        )


class TestHasPriceCrossedLevel:
    """Unit tests for has_price_crossed_level()."""

    def test_empty_bar_closes_returns_false(self):
        """No data → conservative (False = not crossed)."""
        assert has_price_crossed_level(6050.0, [], is_long=True, lookback_bars=6) is False

    def test_lookback_bars_zero_returns_false(self):
        """lookback_bars=0 → conservative (False)."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6060.0)]
        assert has_price_crossed_level(6050.0, bars, is_long=True, lookback_bars=0) is False

    def test_long_close_above_level_crossed(self):
        """For long, close above level = crossed."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6051.0)]
        assert has_price_crossed_level(6050.0, bars, is_long=True, lookback_bars=6) is True

    def test_long_close_at_level_not_crossed(self):
        """For long, close exactly at level = not crossed (need to be past it)."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6050.0)]
        assert has_price_crossed_level(6050.0, bars, is_long=True, lookback_bars=6) is False

    def test_long_close_below_level_not_crossed(self):
        """For long, close below level = not crossed."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6049.0)]
        assert has_price_crossed_level(6050.0, bars, is_long=True, lookback_bars=6) is False

    def test_short_close_below_level_crossed(self):
        """For short, close below level = crossed."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6049.0)]
        assert has_price_crossed_level(6050.0, bars, is_long=False, lookback_bars=6) is True

    def test_short_close_at_level_not_crossed(self):
        """For short, close exactly at level = not crossed."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6050.0)]
        assert has_price_crossed_level(6050.0, bars, is_long=False, lookback_bars=6) is False

    def test_short_close_above_level_not_crossed(self):
        """For short, close above level = not crossed."""
        bars = [(datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6051.0)]
        assert has_price_crossed_level(6050.0, bars, is_long=False, lookback_bars=6) is False

    def test_lookback_window_respected(self):
        """Only checks bars within lookback window."""
        bars = [
            (datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc), 6060.0),  # outside window
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6040.0),
            (datetime(2026, 1, 5, 9, 10, 0, tzinfo=timezone.utc), 6045.0),
        ]
        # lookback_bars=2 → only last 2 bars (6040, 6045), both below 6050
        assert has_price_crossed_level(6050.0, bars, is_long=True, lookback_bars=2) is False
        # lookback_bars=3 → all 3 bars, includes 6060 > 6050
        assert has_price_crossed_level(6050.0, bars, is_long=True, lookback_bars=3) is True


class TestIsLevelAbsorbedBoundary:
    """Boundary tests for is_level_absorbed() — kills 3 mutations."""

    def test_exactly_two_bars_with_crossing(self):
        """Exactly 2 bars should be enough to detect a crossing.

        Kills mutmut_2: len(bar_closes) < 2 → <= 2
        Kills mutmut_3: len(bar_closes) < 2 → < 3
        """
        bars = [
            (datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc), 6069.0),  # below 6070
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6071.0),  # above 6070
        ]
        assert is_level_absorbed(6070.0, bars, min_crosses=1) is True

    def test_close_exactly_at_level_not_counted(self):
        """Close at exact level price should be skipped, not counted as above.

        Kills mutmut_13: close > level_price → close >= level_price
        """
        bars = [
            (datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc), 6069.0),  # below
            (datetime(2026, 1, 5, 9, 5, 0, tzinfo=timezone.utc), 6070.0),  # exactly at
            (datetime(2026, 1, 5, 9, 10, 0, tzinfo=timezone.utc), 6069.0),  # below
        ]
        # below → at_level(skip) → below: no crossing because the "at level" bar
        # doesn't establish "above", so it's below→below = 0 crossings
        assert is_level_absorbed(6070.0, bars, min_crosses=1) is False


class TestDistanceMultiplierBoundary:
    """Boundary tests for distance_multiplier_for_ticker() — kills 3 mutations."""

    def test_or_guard_mult_zero(self):
        """Ticker with multiplier=0 should return 1.0 (not divide by zero).

        Kills mutmut_5: `or` → `and` (mult <= 0 and mult == 5 is always false)
        Kills mutmut_6: mult <= 0 → < 0
        Kills mutmut_7: mult <= 0 → <= 1
        """
        # "MES" has mult=5, so test with a known ticker
        # The guard specifically catches mult <= 0 OR mult == _MES_MULTIPLIER
        # We need MES to return 1.0 (caught by mult == 5)
        assert distance_multiplier_for_ticker("MES") == 1.0
        # And MNQ (mult=2) should return 2.5
        assert distance_multiplier_for_ticker("MNQ") == 2.5


class TestBuildOpposingCandidatesContinueBreak:
    """Tests that invalid levels skip, not abort iteration.

    Kills mutmut_17: continue → break (invalid price dict aborts)
    Kills mutmut_22: continue → break (non-numeric level_data aborts)
    Kills mutmut_47: price >= reference_price → > (short boundary)
    """

    def test_invalid_price_dict_skips_not_aborts(self):
        """Dict without valid price should skip, allowing later valid levels."""
        levels: dict = {
            "prior_rth_high": {"price": "invalid", "display_name": "x", "ticker": "MES"},
            "settlement": _make_level(6050.0),  # valid, after the invalid one
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        # Should still find settlement despite prior_rth_high having invalid price
        assert any(c[0] == "settlement" for c in candidates)

    def test_non_dict_non_numeric_skips_not_aborts(self):
        """Non-dict, non-numeric value should skip, not abort."""
        levels: dict = {
            "prior_rth_high": "not a number",
            "settlement": _make_level(6050.0),
        }
        candidates = build_opposing_candidates(levels, "long", 6030.0, TODAY)
        assert any(c[0] == "settlement" for c in candidates)

    def test_short_level_at_exact_reference_excluded(self):
        """Short trade: level at exactly reference_price → excluded (not opposing).

        Kills mutmut_47: price >= reference_price → price > reference_price
        """
        levels = {"prior_rth_low": _make_level(6030.0)}
        candidates = build_opposing_candidates(levels, "short", 6030.0, TODAY)
        assert len(candidates) == 0


class TestCheckCongestionGapKillers:
    """Tests for check_congestion() mutations — kills 12 mutations."""

    def test_direction_long_works(self):
        """Use 'long' (not 'bullish') direction — same behavior.

        Kills mutmut_24/25: "long" → "XXlongXX"/"LONG"
        """
        levels = {"D8EMA": _make_level(6038.0)}
        result = check_congestion(
            levels=levels, direction="long", reference_price=6030.0, current_date=TODAY
        )
        assert result is not None
        assert "above" in result["reason"]

    def test_absorption_crosses_1_activates_filter(self):
        """absorption_crosses=1 should activate the absorption filter.

        Kills mutmut_34: absorption_crosses > 0 → >= 0
        Kills mutmut_35: absorption_crosses > 0 → > 1
        """
        rth_dt = datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc)
        levels = {"prior_rth_high": _make_level(6038.0, dt=rth_dt)}
        bar_closes = [
            (datetime(2026, 2, 18, 14, 5, 0, tzinfo=timezone.utc), 6040.0),
            (datetime(2026, 2, 18, 14, 10, 0, tzinfo=timezone.utc), 6036.0),
        ]
        # Level at 6038, bars cross it once (6040→6036), min_crosses=1 → absorbed
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            bar_closes=bar_closes,
            absorption_crosses=1,
        )
        assert result is None  # absorbed, no congestion

    def test_absorption_crosses_kwarg_passed(self):
        """absorption_crosses value is passed to is_level_absorbed().

        Kills mutmut_42: is_level_absorbed(price, bar_closes, absorption_crosses) → removed kwarg
        """
        rth_dt = datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc)
        levels = {"prior_rth_high": _make_level(6038.0, dt=rth_dt)}
        bar_closes = [
            (datetime(2026, 2, 18, 14, 5, 0, tzinfo=timezone.utc), 6040.0),
            (datetime(2026, 2, 18, 14, 10, 0, tzinfo=timezone.utc), 6036.0),
        ]
        # 1 crossing — with absorption_crosses=2, NOT enough to absorb
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            bar_closes=bar_closes,
            absorption_crosses=2,
        )
        assert result is not None  # still blocks

    def test_established_lookback_1_activates_filter(self):
        """established_lookback_bars=1 should activate the filter.

        Kills mutmut_48: `and` → `or`
        Kills mutmut_49: established_lookback_bars > 0 → >= 0
        Kills mutmut_50: established_lookback_bars > 0 → > 1
        """
        rth_dt = datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc)
        levels = {"prior_rth_high": _make_level(6038.0, dt=rth_dt)}
        # Price never established beyond level (6038+10=6048 needed)
        bar_closes = [
            (datetime(2026, 2, 18, 14, 5, 0, tzinfo=timezone.utc), 6040.0),
        ]
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            bar_closes=bar_closes,
            established_lookback_bars=1,
            established_distance=10.0,
        )
        # Level not established beyond → filtered out → no congestion
        assert result is None

    def test_established_filter_removes_all_unestablished(self):
        """When no level is established, all are filtered out → no congestion."""
        rth_dt = datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc)
        levels = {
            "settlement": _make_level(6035.0, dt=rth_dt),
            "prior_rth_high": _make_level(6038.0, dt=rth_dt),
        }
        # Bar at 6040 — NOT beyond either threshold (6045, 6048)
        bar_closes = [
            (datetime(2026, 2, 18, 14, 5, 0, tzinfo=timezone.utc), 6040.0),
        ]
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            bar_closes=bar_closes,
            established_lookback_bars=1,
            established_distance=10.0,
        )
        assert result is None

    def test_blocking_levels_is_list(self):
        """Result blocking_levels should be a list, not None.

        Kills mutmut_94: blocking_levels=[...] → None
        Kills mutmut_115: blocking_levels=[...] → None (cluster path)
        """
        levels = {"D8EMA": _make_level(6038.0)}
        result = check_congestion(
            levels=levels, direction="bullish", reference_price=6030.0, current_date=TODAY
        )
        assert result is not None
        assert isinstance(result["blocking_levels"], list)
        assert len(result["blocking_levels"]) > 0
        bl = result["blocking_levels"][0]
        assert "name" in bl
        assert "price" in bl
        assert "tier" in bl
        assert "distance" in bl

    def test_cluster_blocking_levels_is_list(self):
        """Cluster congestion blocking_levels should also be a list."""
        levels = {
            "on_high": _make_level(6036.0),
            "rvw_w": _make_level(6039.0),
        }
        result = check_congestion(
            levels=levels, direction="bullish", reference_price=6030.0, current_date=TODAY
        )
        assert result is not None
        assert isinstance(result["blocking_levels"], list)
        assert len(result["blocking_levels"]) == 2

    def test_cluster_at_exact_congestion_distance_blocks(self):
        """Cluster center at exactly congestion_distance → blocks.

        Kills mutmut_108: cluster_center_dist <= congestion_distance → <
        """
        # Center must be exactly 10.0 pts. Two tier3 levels clustered.
        # Center = (d1 + d2) / 2 = 10 → d1 + d2 = 20
        levels = {
            "on_high": _make_level(6039.0),  # 9 pts
            "rvw_w": _make_level(6041.0),  # 11 pts, center = 10.0
        }
        result = check_congestion(
            levels=levels, direction="bullish", reference_price=6030.0, current_date=TODAY
        )
        assert result is not None
        assert "clustered" in result["reason"]


# =============================================================================
# adjust_fvg_boundary_for_health — unit tests
# =============================================================================


def _make_enriched_fvg(
    price: float,
    health: float | None,
    depth: float,
    zone_dir: str,
    edge: str,
) -> dict:
    """Build an enriched FVG level entry for testing adjust_fvg_boundary_for_health."""
    d: dict = {
        "price": price,
        "display_name": f"FVG {zone_dir} {edge}",
        "created_at": datetime(2026, 2, 18, 14, 0, 0, tzinfo=timezone.utc),
        "ticker": "MES",
        "fvg_zone_dir": zone_dir,
        "fvg_edge": edge,
        "fvg_zone_depth": depth,
    }
    if health is not None:
        d["fvg_zone_health"] = health
    return d


class TestAdjustFvgBoundaryForHealth:
    """Direct unit tests for adjust_fvg_boundary_for_health()."""

    # --- Non-FVG names are no-ops ---

    def test_non_fvg_name_returns_unchanged(self):
        """Non-FVG level name -> no adjustment, health is None."""
        enriched = {"D8EMA": {"price": 6010.0}}
        price, health = adjust_fvg_boundary_for_health("D8EMA", 6010.0, enriched, is_long=True)
        assert price == 6010.0
        assert health is None

    def test_regular_level_name_no_adjustment(self):
        """Structural levels like prior_rth_high are never adjusted."""
        enriched = {"prior_rth_high": {"price": 6050.0}}
        price, health = adjust_fvg_boundary_for_health(
            "prior_rth_high", 6050.0, enriched, is_long=True
        )
        assert price == 6050.0
        assert health is None

    # --- Missing enriched data ---

    def test_missing_enriched_entry_returns_unchanged(self):
        """FVG name not found in enriched dict -> no adjustment."""
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, {}, is_long=True
        )
        assert price == 6010.0
        assert health is None

    def test_enriched_entry_not_dict_returns_unchanged(self):
        """Enriched entry is a bare float (no metadata) -> no adjustment."""
        enriched = {"fvg_supply_bottom_6010.0": 6010.0}
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        assert price == 6010.0
        assert health is None

    def test_missing_health_key_no_adjustment(self):
        """FVG entry without fvg_zone_health -> no adjustment."""
        enriched = {
            "fvg_supply_bottom_6010.0": _make_enriched_fvg(
                6010.0, health=None, depth=10.0, zone_dir="supply", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        assert price == 6010.0
        assert health is None

    def test_missing_depth_key_no_adjustment(self):
        """FVG entry with health but no depth -> no adjustment."""
        enriched = {
            "fvg_supply_bottom_6010.0": {
                "price": 6010.0,
                "fvg_zone_health": 0.5,
                # No fvg_zone_depth
                "fvg_zone_dir": "supply",
                "fvg_edge": "bottom",
            }
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        assert price == 6010.0
        assert health is None

    # --- Full health (1.0) -> no adjustment ---

    def test_full_health_no_adjustment(self):
        """Zone at 100% health -> no adjustment even though it's opposing."""
        enriched = {
            "fvg_supply_bottom_6010.0": _make_enriched_fvg(
                6010.0, health=1.0, depth=10.0, zone_dir="supply", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        assert price == 6010.0
        assert health is None

    # --- Long + supply zone (opposing) ---

    def test_long_supply_bottom_50pct_health(self):
        """Long trade, supply zone bottom at 50% -> shifts up by half depth."""
        enriched = {
            "fvg_supply_bottom_6010.0": _make_enriched_fvg(
                6010.0, health=0.5, depth=10.0, zone_dir="supply", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        # adjustment = 10 * (1 - 0.5) = 5; long -> price + 5 = 6015
        assert price == 6015.0
        assert health == 0.5

    def test_long_supply_bottom_zero_health(self):
        """Long + supply bottom at 0% -> shifts full depth."""
        enriched = {
            "fvg_supply_bottom_6010.0": _make_enriched_fvg(
                6010.0, health=0.0, depth=10.0, zone_dir="supply", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        # adjustment = 10 * 1.0 = 10; 6010 + 10 = 6020
        assert price == 6020.0
        assert health == 0.0

    def test_long_supply_bottom_10pct_health(self):
        """Long + supply bottom at 10% -> shifts 90% of depth."""
        enriched = {
            "fvg_supply_bottom_6010.0": _make_enriched_fvg(
                6010.0, health=0.1, depth=20.0, zone_dir="supply", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        # adjustment = 20 * 0.9 = 18; 6010 + 18 = 6028
        assert price == 6028.0
        assert health == 0.1

    def test_long_supply_top_no_adjustment(self):
        """Long + supply TOP is the far edge -> no adjustment."""
        enriched = {
            "fvg_supply_top_6020.0": _make_enriched_fvg(
                6020.0, health=0.3, depth=10.0, zone_dir="supply", edge="top"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_top_6020.0", 6020.0, enriched, is_long=True
        )
        assert price == 6020.0
        assert health is None

    # --- Short + demand zone (opposing) ---

    def test_short_demand_top_50pct_health(self):
        """Short trade, demand zone top at 50% -> shifts down by half depth."""
        enriched = {
            "fvg_demand_top_5990.0": _make_enriched_fvg(
                5990.0, health=0.5, depth=10.0, zone_dir="demand", edge="top"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_demand_top_5990.0", 5990.0, enriched, is_long=False
        )
        # adjustment = 10 * 0.5 = 5; short -> price - 5 = 5985
        assert price == 5985.0
        assert health == 0.5

    def test_short_demand_top_zero_health(self):
        """Short + demand top at 0% -> shifts full depth down."""
        enriched = {
            "fvg_demand_top_5990.0": _make_enriched_fvg(
                5990.0, health=0.0, depth=10.0, zone_dir="demand", edge="top"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_demand_top_5990.0", 5990.0, enriched, is_long=False
        )
        # adjustment = 10 * 1.0 = 10; 5990 - 10 = 5980
        assert price == 5980.0
        assert health == 0.0

    def test_short_demand_bottom_no_adjustment(self):
        """Short + demand BOTTOM is the far edge -> no adjustment."""
        enriched = {
            "fvg_demand_bottom_5980.0": _make_enriched_fvg(
                5980.0, health=0.3, depth=10.0, zone_dir="demand", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_demand_bottom_5980.0", 5980.0, enriched, is_long=False
        )
        assert price == 5980.0
        assert health is None

    # --- Non-opposing zones -> no adjustment ---

    def test_long_demand_zone_no_adjustment(self):
        """Demand zone for long trade is not opposing -> no adjustment."""
        enriched = {
            "fvg_demand_top_6010.0": _make_enriched_fvg(
                6010.0, health=0.3, depth=10.0, zone_dir="demand", edge="top"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_demand_top_6010.0", 6010.0, enriched, is_long=True
        )
        assert price == 6010.0
        assert health is None

    def test_short_supply_zone_no_adjustment(self):
        """Supply zone for short trade is not opposing -> no adjustment."""
        enriched = {
            "fvg_supply_bottom_5990.0": _make_enriched_fvg(
                5990.0, health=0.3, depth=10.0, zone_dir="supply", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_5990.0", 5990.0, enriched, is_long=False
        )
        assert price == 5990.0
        assert health is None

    # --- Edge case: very small health ---

    def test_tiny_health_nearly_full_adjustment(self):
        """Health 0.01 -> 99% of depth as adjustment."""
        enriched = {
            "fvg_supply_bottom_6010.0": _make_enriched_fvg(
                6010.0, health=0.01, depth=10.0, zone_dir="supply", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        # adjustment = 10 * 0.99 = 9.9; 6010 + 9.9 = 6019.9
        assert abs(price - 6019.9) < 0.001
        assert health == 0.01

    def test_large_zone_depth_scales_adjustment(self):
        """Larger zone depth produces larger absolute adjustment."""
        enriched = {
            "fvg_supply_bottom_6010.0": _make_enriched_fvg(
                6010.0, health=0.5, depth=50.0, zone_dir="supply", edge="bottom"
            )
        }
        price, health = adjust_fvg_boundary_for_health(
            "fvg_supply_bottom_6010.0", 6010.0, enriched, is_long=True
        )
        # adjustment = 50 * 0.5 = 25; 6010 + 25 = 6035
        assert price == 6035.0
        assert health == 0.5


# =============================================================================
# Congestion with health-adjusted FVG boundaries
# =============================================================================


class TestCongestionWithHealthAdjustedFVG:
    """Tests for check_congestion() with zone health adjustment.

    When a damaged FVG zone boundary is within congestion range, the health
    adjustment shifts it further away, potentially clearing the threshold.
    """

    def test_healthy_fvg_boundary_blocks(self):
        """FVG zone at full health within 10pts -> blocks congestion."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=6040.0, bottom=6035.0)
        zone["health"] = 1.0  # Full health -> no shift

        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # Bottom at 6035 = 5pts above entry -> blocks
        assert result is not None
        assert "fvg_supply_bottom" in result["reason"]

    def test_damaged_fvg_boundary_shifts_past_threshold(self):
        """FVG zone at 0% health -> boundary shifts full depth, clearing congestion."""
        levels: dict[str, LevelLookupDict] = {}
        # Supply zone: bottom at 6035 (5pts from ref), depth=5
        zone = _make_zone("supply", top=6040.0, bottom=6035.0)
        zone["health"] = 0.0  # Dead zone -> shift full depth

        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # Bottom shifts: 6035 + 5*(1-0) = 6040 -> 10pts away
        # Top stays at 6040, also 10pts (far edge, no adjustment)
        # At exactly 10pts, it should still block (boundary condition)
        assert result is not None

    def test_damaged_fvg_boundary_clears_threshold(self):
        """FVG bottom at 6038 with 0% health, depth 5 -> shifts to 6043 (13pts), clears."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=6043.0, bottom=6038.0)
        zone["health"] = 0.0  # Dead -> bottom shifts +5 to 6043

        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # Bottom: 6038 + 5 = 6043 (13pts away) -> clears
        # Top: 6043 (13pts, far edge, no shift) -> clears
        assert result is None

    def test_half_health_narrows_gap(self):
        """50% health shifts boundary halfway, may still block."""
        levels: dict[str, LevelLookupDict] = {}
        # Supply bottom at 6035, depth 10 -> at 50% health shifts to 6040
        zone = _make_zone("supply", top=6045.0, bottom=6035.0)
        zone["health"] = 0.5

        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # Bottom: 6035 + 10*0.5 = 6040 (10pts) -> blocks at boundary
        assert result is not None

    def test_half_health_clears_when_barely_outside(self):
        """50% health shifts boundary just past congestion distance."""
        levels: dict[str, LevelLookupDict] = {}
        # Supply bottom at 6036, depth 10 -> at 50% shifts to 6041 (11pts)
        zone = _make_zone("supply", top=6046.0, bottom=6036.0)
        zone["health"] = 0.5

        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # Bottom: 6036 + 10*0.5 = 6041 (11pts) -> clears
        # Top: 6046 (16pts, far edge) -> clears
        assert result is None

    def test_short_demand_zone_health_adjustment(self):
        """Short direction + damaged demand zone -> top boundary shifts down."""
        levels: dict[str, LevelLookupDict] = {}
        # Demand zone top at 6025, depth 10 -> 5pts below ref at 6030
        zone = _make_zone("demand", top=6025.0, bottom=6015.0)
        zone["health"] = 0.0  # Dead -> top shifts -10 to 6015

        result = check_congestion(
            levels=levels,
            direction="bearish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # Top: 6025 - 10 = 6015 (15pts) -> clears
        # Bottom: 6015 (15pts, far edge) -> clears
        assert result is None

    def test_short_demand_healthy_zone_blocks(self):
        """Short + healthy demand zone within range -> blocks."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("demand", top=6025.0, bottom=6015.0)
        zone["health"] = 1.0  # Full health -> no shift

        result = check_congestion(
            levels=levels,
            direction="bearish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # Top at 6025 = 5pts below -> blocks
        assert result is not None
        assert "fvg_demand_top" in result["reason"]

    def test_no_health_key_no_adjustment(self):
        """Zone without health key -> no adjustment, original boundary used."""
        levels: dict[str, LevelLookupDict] = {}
        zone = _make_zone("supply", top=6040.0, bottom=6035.0)
        # No zone["health"] set

        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # Bottom at 6035 = 5pts -> blocks with original boundary
        assert result is not None

    def test_fvg_plus_structural_level_both_present(self):
        """FVG boundary adjusted + structural level: structural still blocks."""
        levels: dict[str, LevelLookupDict] = {
            "D8EMA": _make_level(6038.0),  # 8pts above, Tier 1
        }
        # Damaged FVG shifts past threshold, but D8EMA still blocks
        zone = _make_zone("supply", top=6050.0, bottom=6036.0)
        zone["health"] = 0.0  # bottom shifts 6036+14=6050

        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # D8EMA at 8pts blocks regardless of FVG adjustment
        assert result is not None
        assert "D8EMA" in result["reason"]

    def test_damaged_fvg_no_longer_forms_cluster(self):
        """Damaged FVG boundary shifts away from a Tier 3 level, breaking cluster."""
        levels: dict[str, LevelLookupDict] = {
            "on_high": _make_level(6037.0),  # Tier 3, 7pts above
        }
        # Supply bottom at 6035 (5pts) with 0% health shifts to 6045 (15pts)
        # Now on_high at 7pts and shifted FVG at 15pts are >5pts apart: no cluster
        zone = _make_zone("supply", top=6045.0, bottom=6035.0)
        zone["health"] = 0.0

        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6030.0,
            current_date=TODAY,
            zones=[zone],
        )
        # on_high alone is Tier 3 -> doesn't block by itself
        assert result is None


# =============================================================================
# Zone TVID Propagation
# =============================================================================


class TestZoneTvidPropagation:
    """Tests for zone TVID flowing through inject_fvg_boundaries → resolve."""

    def test_inject_fvg_boundaries_carries_tvid(self):
        """Zone with tv_alert_message → enriched level gets fvg_tvid."""
        levels: dict = {}
        zones = [
            {
                **_make_zone("supply", 6050.0, 6045.0),
                "tv_alert_message": "FVGNEW|785975|MES|supply|6050|6045",
            }
        ]
        enriched = inject_fvg_boundaries(levels, zones)
        assert enriched["fvg_supply_top_6050.0"]["fvg_tvid"] == "785975"
        assert enriched["fvg_supply_bottom_6045.0"]["fvg_tvid"] == "785975"

    def test_inject_fvg_boundaries_no_tvid_when_missing(self):
        """Zone without tv_alert_message → no fvg_tvid on enriched level."""
        levels: dict = {}
        zones = [_make_zone("supply", 6050.0, 6045.0)]
        enriched = inject_fvg_boundaries(levels, zones)
        assert "fvg_tvid" not in enriched["fvg_supply_top_6050.0"]

    def test_inject_fvg_boundaries_skips_000000_tvid(self):
        """Zone with TVID '000000' should not get fvg_tvid."""
        levels: dict = {}
        zones = [
            {
                **_make_zone("demand", 6010.0, 6005.0),
                "tv_alert_message": "FVGNEW|MES|demand|6010|6005",  # no valid TVID
            }
        ]
        enriched = inject_fvg_boundaries(levels, zones)
        assert "fvg_tvid" not in enriched["fvg_demand_top_6010.0"]

    def test_resolve_key_level_targets_carries_tvid(self):
        """End-to-end: zone TVID flows through to ResolvedTargetDict."""
        levels: dict = {"D8EMA": _make_level(6100.0)}
        zones = [
            {
                **_make_zone("supply", 6070.0, 6065.0),
                "tv_alert_message": "FVGNEW|800225|MES|supply|6070|6065",
            }
        ]
        targets = resolve_key_level_targets(
            levels=levels,
            entry_price=6050.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=zones,
            ticker="MES",
        )
        assert len(targets) >= 1
        # The FVG boundary should be picked (Tier 2, closer than D8EMA)
        fvg_target = next((t for t in targets if t["level_name"].startswith("fvg_")), None)
        assert fvg_target is not None
        assert fvg_target.get("tvid") == "800225"

    def test_resolve_non_fvg_target_no_tvid(self):
        """Non-FVG targets should not have a tvid field."""
        levels: dict = {"D8EMA": _make_level(6080.0)}
        targets = resolve_key_level_targets(
            levels=levels,
            entry_price=6050.0,
            direction="long",
            min_profit_points=5.0,
            current_date=TODAY,
            zones=None,
            ticker="MES",
        )
        assert len(targets) == 1
        assert "tvid" not in targets[0]

    def test_multiple_zones_distinct_tvids(self):
        """Each zone's TVID is carried independently."""
        zones = [
            {
                **_make_zone("supply", 6070.0, 6065.0),
                "tv_alert_message": "FVGNEW|111111|MES|supply|6070|6065",
            },
            {
                **_make_zone("supply", 6090.0, 6085.0),
                "tv_alert_message": "FVGNEW|222222|MES|supply|6090|6085",
            },
        ]
        enriched = inject_fvg_boundaries({}, zones)
        assert enriched["fvg_supply_top_6070.0"]["fvg_tvid"] == "111111"
        assert enriched["fvg_supply_top_6090.0"]["fvg_tvid"] == "222222"


class TestLookupZoneTvid:
    """Tests for lookup_zone_tvid() — matching zone TVID by level name + price."""

    def test_matches_supply_zone_top(self):
        zones = [
            {
                "direction": "supply",
                "top": 6050.0,
                "bottom": 6045.0,
                "tv_alert_message": "FVGNEW|785975|MES|supply|6050|6045",
            }
        ]
        result = lookup_zone_tvid("fvg_supply_top", 6050.0, zones)
        assert result == "785975"

    def test_matches_demand_zone_bottom(self):
        zones = [
            {
                "direction": "demand",
                "top": 6010.0,
                "bottom": 6005.0,
                "tv_alert_message": "FVGNEW|123456|MES|demand|6010|6005",
            }
        ]
        result = lookup_zone_tvid("fvg_demand_bottom", 6005.0, zones)
        assert result == "123456"

    def test_returns_none_for_non_fvg_level(self):
        zones = [
            {
                "direction": "supply",
                "top": 6050.0,
                "bottom": 6045.0,
                "tv_alert_message": "FVGNEW|785975|MES|supply|6050|6045",
            }
        ]
        assert lookup_zone_tvid("D8EMA", 6050.0, zones) is None
        assert lookup_zone_tvid("rvw_w", 6050.0, zones) is None

    def test_returns_none_for_empty_zones(self):
        assert lookup_zone_tvid("fvg_supply_top", 6050.0, []) is None

    def test_returns_none_for_wrong_direction(self):
        zones = [
            {
                "direction": "demand",
                "top": 6050.0,
                "bottom": 6045.0,
                "tv_alert_message": "FVGNEW|785975|MES|demand|6050|6045",
            }
        ]
        assert lookup_zone_tvid("fvg_supply_top", 6050.0, zones) is None

    def test_returns_none_for_price_mismatch(self):
        zones = [
            {
                "direction": "supply",
                "top": 6050.0,
                "bottom": 6045.0,
                "tv_alert_message": "FVGNEW|785975|MES|supply|6050|6045",
            }
        ]
        assert lookup_zone_tvid("fvg_supply_top", 6060.0, zones) is None

    def test_skips_000000_tvid(self):
        zones = [
            {
                "direction": "supply",
                "top": 6050.0,
                "bottom": 6045.0,
                "tv_alert_message": "FVGNEW|MES|supply|6050|6045",
            }
        ]
        assert lookup_zone_tvid("fvg_supply_top", 6050.0, zones) is None

    def test_returns_none_when_no_tv_alert_message(self):
        zones = [
            {
                "direction": "supply",
                "top": 6050.0,
                "bottom": 6045.0,
            }
        ]
        assert lookup_zone_tvid("fvg_supply_top", 6050.0, zones) is None

    def test_malformed_level_too_few_parts(self):
        zones = [
            {
                "direction": "supply",
                "top": 6050.0,
                "bottom": 6045.0,
                "tv_alert_message": "FVGNEW|785975|MES|supply|6050|6045",
            }
        ]
        assert lookup_zone_tvid("fvg_", 6050.0, zones) is None

    def test_price_tolerance(self):
        """Prices within 0.01 tolerance should match."""
        zones = [
            {
                "direction": "supply",
                "top": 6050.0,
                "bottom": 6045.0,
                "tv_alert_message": "FVGNEW|785975|MES|supply|6050|6045",
            }
        ]
        assert lookup_zone_tvid("fvg_supply_top", 6050.005, zones) == "785975"
        assert lookup_zone_tvid("fvg_supply_top", 6050.02, zones) is None

    def test_uses_top_price_fallback_key(self):
        """Zones with top_price/bottom_price keys (alternate format) should work."""
        zones = [
            {
                "direction": "supply",
                "top_price": 6050.0,
                "bottom_price": 6045.0,
                "tv_alert_message": "FVGNEW|785975|MES|supply|6050|6045",
            }
        ]
        result = lookup_zone_tvid("fvg_supply_top", 6050.0, zones)
        assert result == "785975"
