"""
Unit tests for the pure confluence scoring (score_confluence).

Covers signed approach-side vote netting, per-source cap, RSI/TRC overlays,
grading, direction, and the alert-direction filter. No DB / I/O.
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from constants.levels import ComputedMaSpec
from schemas.confluence import ConfluenceConfig
from subscribers.confluence_detector_subscriber import (
    ScoredLevel,
    _approach_met,
    _bucket_start,
    _canonical_level_name,
    _dedup_rvw_levels,
    _fvg_edges,
    _MaTracker,
    _rvw_centerline_db_name,
    _session_key,
    _slope_factor,
    _update_swing,
    _zone_already_fired,
    score_confluence,
)


def _cfg(**over) -> ConfluenceConfig:
    return ConfluenceConfig(**over)


def _score(price, pairs, cfg, rsi_dir=0, trc_dir=0):
    """Score from (source, price) pairs at unit weight — the pre-weighting call shape."""
    return score_confluence(price, [ScoredLevel(s, p) for s, p in pairs], cfg, rsi_dir, trc_dir)


PRICE = 1000.0


def test_support_below_votes_long():
    # Three distinct sources with a level just below price → +3 net, LONG.
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]
    s = _score(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    assert s.net == 3
    assert s.setup_dir == 1
    assert s.dir_word == "LONG"
    assert s.grade == "B+"  # total 3


def test_resistance_above_votes_short():
    levels = [("KDL", 1005.0), ("VPL", 1004.0), ("MA", 1003.0)]
    s = _score(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    assert s.net == -3
    assert s.setup_dir == -1
    assert s.dir_word == "SHORT"


def test_opposing_votes_cancel():
    # Two long sources, two short sources → net 0, no direction, grade B.
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 1005.0), ("RVW", 1004.0)]
    s = _score(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    assert s.net == 0
    assert s.setup_dir == 0
    assert s.grade == "B"
    assert not s.should_fire


def test_per_source_cap_limits_dense_stack():
    # One source with 5 levels below price, cap 3 → vote capped at +3.
    levels = [("MA", 999.0), ("MA", 998.0), ("MA", 997.0), ("MA", 996.0), ("MA", 995.0)]
    s = _score(PRICE, levels, _cfg(per_source_vote_cap=3), rsi_dir=0, trc_dir=0)
    assert s.net == 3


def test_rsi_agree_adds_one():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # net +3
    s = _score(PRICE, levels, _cfg(), rsi_dir=1, trc_dir=0)
    assert s.total == 4  # 3 + 1
    assert s.grade == "A"
    assert s.rsi_signed == 1


def test_rsi_conflict_subtracts_one():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # net +3 (long)
    s = _score(PRICE, levels, _cfg(), rsi_dir=-1, trc_dir=0)
    assert s.rsi_signed == -1
    assert s.total == 2
    assert s.conflict is True


def test_rsi_provides_direction_when_levels_tie():
    levels = [("KDL", 995.0), ("MA", 1005.0)]  # net 0
    s = _score(PRICE, levels, _cfg(), rsi_dir=1, trc_dir=0)
    assert s.setup_dir == 1
    assert s.rsi_signed == 1


def test_trc_counter_penalty():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # net +3 long
    s = _score(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=-1)
    assert s.trc_signed == -1
    assert s.total == 2


def test_trc_with_setup_no_penalty():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # net +3 long
    s = _score(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=1)
    assert s.trc_signed == 0
    assert s.total == 3


def test_aplus_grade():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0), ("RVW", 998.0)]  # net +4
    s = _score(PRICE, levels, _cfg(), rsi_dir=1, trc_dir=0)  # +1 → 5
    assert s.grade == "A+"
    assert s.should_fire


def test_min_grade_filter():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # B+ total 3
    s = _score(PRICE, levels, _cfg(min_grade="A"), rsi_dir=0, trc_dir=0)
    assert s.grade == "B+"
    assert s.should_fire is False


def test_alert_dir_filter_blocks_short():
    levels = [("KDL", 1005.0), ("VPL", 1004.0), ("MA", 1003.0)]  # short B+
    s = _score(PRICE, levels, _cfg(alert_dir="Long only"), rsi_dir=0, trc_dir=0)
    assert s.setup_dir == -1
    assert s.should_fire is False


def test_vwap_required_blocks_without_rvw():
    # net +3 B+ but no RVW on the setup side → blocked, reason flagged.
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]
    s = _score(PRICE, levels, _cfg(min_grade="B+"), rsi_dir=0, trc_dir=0)
    assert s.grade == "B+"
    assert s.should_fire is False
    assert s.vwap_required_unmet is True


def test_vwap_required_allows_with_rvw_on_setup_side():
    levels = [("RVW", 995.0), ("VPL", 996.0)]  # net +2 long, RVW long
    s = _score(PRICE, levels, _cfg(grade_bplus=2, min_grade="B+"), rsi_dir=0, trc_dir=0)
    assert s.should_fire is True
    assert s.vwap_required_unmet is False


def test_vwap_required_ignores_opposing_rvw():
    # RVW resists above (short vote) while setup is long → doesn't satisfy the requirement.
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 994.0), ("RVW", 1005.0)]
    s = _score(PRICE, levels, _cfg(min_grade="B"), rsi_dir=0, trc_dir=0)
    assert s.setup_dir == 1
    assert s.vwap_required_unmet is True
    assert s.should_fire is False


def test_vwap_requirement_off_allows_without_rvw():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]
    s = _score(
        PRICE, levels, _cfg(require_vwap_for_grade=False, min_grade="B+"), rsi_dir=0, trc_dir=0
    )
    assert s.should_fire is True
    assert s.vwap_required_unmet is False


def test_contributing_records_sources():
    levels = [("KDL", 995.0), ("MA", 1005.0)]
    s = _score(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    by_src = {c["source"]: c for c in s.contributing}
    assert by_src["KDL"]["side"] == "long"
    assert by_src["MA"]["side"] == "short"


# --- _dedup_rvw_levels (per-anchor + overlap collapse + daily-anchor swap) -------------


def test_dedup_bands_are_independent_levels():
    # De-collapsed: the centerline and each σ band vote independently (each mapped to its own
    # band-distinct registry name), so all three survive when not price-clustered.
    rows = [
        ("rvw_m", "Monthly VWAP", 992.0),
        ("rvw_m_u1", "Monthly VWAP +1σ", 1008.0),
        ("rvw_m_l1", "Monthly VWAP -1σ", 998.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=0.0, in_alt_window=False)
    assert {reg for reg, _, _ in out} == {"rvw_m", "rvw_m_u1", "rvw_m_l1"}


def test_dedup_tight_band_merges_with_centerline():
    # A σ band within cluster width of its centerline still collapses to one vote (nearest price).
    rows = [("rvw_d", "Daily VWAP", 999.0), ("rvw_d_u1", "Daily VWAP +1σ", 1002.0)]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=5.0, in_alt_window=False)
    assert out == [("rvw_d", "Daily VWAP", 999.0)]


def test_dedup_distinct_anchors_survive_when_not_overlapping():
    rows = [
        ("rvw_d", "Daily VWAP", 998.0),
        ("rvw_w", "Weekly VWAP", 980.0),
        ("rvw_m", "Monthly VWAP", 1020.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=5.0, in_alt_window=False)
    assert {label for _, label, _ in out} == {"Daily VWAP", "Weekly VWAP", "Monthly VWAP"}


def test_dedup_overlapping_anchors_collapse_to_nearest():
    # Weekly ≈ daily just after a weekly reset — within cluster width → one vote.
    rows = [
        ("rvw_d", "Daily VWAP", 997.0),
        ("rvw_w", "Weekly VWAP", 999.0),
        ("rvw_m", "Monthly VWAP", 1020.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=5.0, in_alt_window=False)
    labels = {label for _, label, _ in out}
    assert "Monthly VWAP" in labels
    assert labels & {"Daily VWAP", "Weekly VWAP"} == {"Weekly VWAP"}  # nearer of the pair
    assert len(out) == 2


def test_dedup_daily_swap_out_of_window_uses_2100_anchor():
    rows = [
        ("rvw_d", "Daily VWAP", 998.0),
        ("rvw_dalt", "Daily VWAP (15:00)", 995.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=0.0, in_alt_window=False)
    assert out == [("rvw_d", "Daily VWAP", 998.0)]


def test_dedup_daily_swap_in_window_uses_1500_anchor():
    rows = [
        ("rvw_d", "Daily VWAP", 998.0),
        ("rvw_dalt", "Daily VWAP (15:00)", 995.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=0.0, in_alt_window=True)
    assert out == [("rvw_d", "Daily VWAP (15:00)", 995.0)]


def test_dedup_daily_swap_bands_follow_the_selected_anchor():
    # In window, the 21:00 daily AND its bands drop; only the 15:00 anchor survives.
    rows = [
        ("rvw_d", "Daily VWAP", 999.0),
        ("rvw_d_u1", "Daily VWAP +1σ", 1001.0),
        ("rvw_dalt", "Daily VWAP (15:00)", 990.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=0.0, in_alt_window=True)
    assert out == [("rvw_d", "Daily VWAP (15:00)", 990.0)]


def test_canonical_level_name_maps_rvw_variants_to_band_registry():
    # RVW variants map to their BAND-distinct registry name; the 15:00 alt-daily folds into the
    # daily family so its centerline/bands share the daily registry names.
    assert _canonical_level_name("RVW", "rvw_d") == "rvw_d"
    assert _canonical_level_name("RVW", "rvw_d_u1") == "rvw_d_u1"
    assert _canonical_level_name("RVW", "rvw_d_l1") == "rvw_d_l1"
    assert _canonical_level_name("RVW", "rvw_dalt") == "rvw_d"
    assert _canonical_level_name("RVW", "rvw_dalt_u1") == "rvw_d_u1"
    assert _canonical_level_name("RVW", "rvw_w_l1") == "rvw_w_l1"


def test_canonical_level_name_is_identity_for_static_sources():
    assert _canonical_level_name("KDL", "prior_rth_high") == "prior_rth_high"
    assert _canonical_level_name("VPL", "c_poc") == "c_poc"
    assert _canonical_level_name("MA", "D200SMA") == "D200SMA"


# --- Intraday-MA tracker (native compute of 1m 200 SMA / 5m 21 EMA + slope) -----------

_UTC = timezone.utc


def test_bucket_start_floors_to_interval():
    ts = datetime(2026, 1, 2, 9, 37, 42, tzinfo=_UTC)
    assert _bucket_start(ts, 1) == datetime(2026, 1, 2, 9, 37, tzinfo=_UTC)
    assert _bucket_start(ts, 5) == datetime(2026, 1, 2, 9, 35, tzinfo=_UTC)


def test_ma_tracker_sma_value_and_slope():
    spec = ComputedMaSpec("t", "IMA", 1, 3, "SMA", "T")
    tr = _MaTracker(spec)
    b = _bucket_start(datetime(2026, 1, 2, 9, 30, tzinfo=_UTC), 1)
    tr.seed([10, 20, 30, 40, 50, 60], b, 60.0)
    assert tr.value == 50  # mean(40,50,60)
    assert tr.slope == 30  # 50 − 20 (3 completed bars back)


def test_ma_tracker_appends_completed_bar_on_bucket_roll():
    spec = ComputedMaSpec("t", "IMA", 1, 3, "SMA", "T")
    tr = _MaTracker(spec)
    b0 = _bucket_start(datetime(2026, 1, 2, 9, 30, tzinfo=_UTC), 1)
    tr.seed([10, 20, 30], b0, 30.0)
    assert tr.value == 20
    # Same minute → developing bar, no append.
    tr.update(datetime(2026, 1, 2, 9, 30, 40, tzinfo=_UTC), 40.0)
    assert tr.value == 20
    # Next minute → the 9:30 bar closes at its last seen price (40) and is appended.
    tr.update(datetime(2026, 1, 2, 9, 31, 5, tzinfo=_UTC), 99.0)
    assert tr.closes[-1] == 40.0
    assert tr.value == 30  # mean(20,30,40)


def test_ma_tracker_value_none_until_period_met():
    spec = ComputedMaSpec("t", "IMA", 1, 200, "SMA", "T")
    tr = _MaTracker(spec)
    b = _bucket_start(datetime(2026, 1, 2, 9, 30, tzinfo=_UTC), 1)
    tr.seed([1.0, 2.0, 3.0], b, 3.0)  # far short of 200
    assert tr.value is None
    assert tr.slope == 0.0


# --- Weighted contributions + slope-as-multiplier ------------------------------------


def test_unit_weight_reduces_to_integer_model():
    # All weights 1.0, no slope on these levels → identical to the prior integer scoring.
    levels = [ScoredLevel("KDL", 995.0), ScoredLevel("VPL", 996.0), ScoredLevel("MA", 997.0)]
    s = score_confluence(PRICE, levels, _cfg(), 0, 0)
    assert s.net == 3.0 and s.total == 3.0 and s.grade == "B+"


def test_per_level_weight_amplifies_then_source_cap_binds():
    levels = [ScoredLevel("IMA", 995.0, weight=3.0), ScoredLevel("KDL", 996.0, weight=1.0)]
    s = score_confluence(PRICE, levels, _cfg(require_vwap_for_grade=False), 0, 0)
    assert s.net == 4.0  # IMA 3.0 (at cap) + KDL 1.0
    by_src = {c["source"]: c["vote"] for c in s.contributing}
    assert by_src["IMA"] == 3.0  # capped at default per_source_vote_cap 3.0


def test_fractional_weight_lowers_contribution():
    levels = [ScoredLevel("KDL", 995.0, weight=0.5), ScoredLevel("VPL", 996.0, weight=0.5)]
    s = score_confluence(PRICE, levels, _cfg(require_vwap_for_grade=False), 0, 0)
    assert s.net == 1.0


def test_slope_diverging_support_attenuates_to_zero():
    # Slope weighting is always on: a falling support (against the long) is negated at scale.
    levels = [ScoredLevel("IMA", 995.0, weight=1.0, slope=-5.0)]  # falling support = against
    cfg = _cfg(require_vwap_for_grade=False, slope_scale_pts=5.0)
    assert score_confluence(PRICE, levels, cfg, 0, 0).net == 0.0


def test_slope_aligned_support_amplifies_to_ceiling():
    levels = [ScoredLevel("IMA", 995.0, weight=1.0, slope=+5.0)]  # rising support = aligned
    cfg = _cfg(require_vwap_for_grade=False, slope_scale_pts=5.0)
    # aligned = +5, clamp(5/5)=+1 → factor 2 (the fixed ceiling now the ±1 clamp).
    assert score_confluence(PRICE, levels, cfg, 0, 0).net == 2.0


def test_slope_factor_flat_and_deadband_are_full():
    assert _slope_factor(0.0, 1, 1.0, 5.0) == 1.0  # flat
    assert _slope_factor(0.5, 1, 1.0, 5.0) == 1.0  # within deadband → full
    assert _slope_factor(0.5, -1, 1.0, 5.0) == 1.0  # resistance, tiny slope → full


def test_slope_factor_resistance_side():
    # Resistance (above price, side −1): a FALLING MA (slope<0) converges into price → amplify.
    assert _slope_factor(-5.0, -1, 0.0, 5.0) == 2.0  # falling resistance = aligned (with the short)
    assert _slope_factor(+5.0, -1, 0.0, 5.0) == 0.0  # rising resistance = against → negated


def test_per_level_slope_override_uses_its_own_scale():
    # A level carrying its own slope_scale/deadband (RVW's point-scaled knobs) is weighted by
    # THOSE, not the MA-calibrated cfg.slope_* values.
    cfg = _cfg(require_vwap_for_grade=False, slope_scale_pts=5.0, slope_deadband_pts=0.0)
    lvl = ScoredLevel("RVW", 995.0, weight=1.0, slope=4.0, slope_deadband=0.0, slope_scale=8.0)
    # rising support (side +1): 4/8 = 0.5 → factor 1.5 (NOT the cfg 4/5 = 0.8 → 1.8).
    assert score_confluence(PRICE, [lvl], cfg, 0, 0).net == pytest.approx(1.5)


def test_slope_override_none_falls_back_to_cfg():
    cfg = _cfg(require_vwap_for_grade=False, slope_scale_pts=5.0, slope_deadband_pts=0.0)
    lvl = ScoredLevel("IMA", 995.0, weight=1.0, slope=4.0)  # no override → cfg scale
    assert score_confluence(PRICE, [lvl], cfg, 0, 0).net == pytest.approx(1.8)


def test_rvw_centerline_db_name():
    assert _rvw_centerline_db_name("rvw_d", False) == "rvw_d"
    assert _rvw_centerline_db_name("rvw_d_u1", False) == "rvw_d"  # σ band inherits centerline
    assert _rvw_centerline_db_name("rvw_d", True) == "rvw_dalt"  # 21:00–00:00 swap window
    assert _rvw_centerline_db_name("rvw_d_l1", True) == "rvw_dalt"
    assert _rvw_centerline_db_name("rvw_w_u1", False) == "rvw_w"
    assert _rvw_centerline_db_name("c_poc", False) is None  # non-RVW


# --- _fvg_edges (nearest active FVG on the approach side) ------------------------------


def test_fvg_demand_below_pristine_uses_top_edge():
    # Demand zone fully below price, pristine → near (upper) edge = top; no supply.
    d, s = _fvg_edges([("demand", 995.0, 990.0, 1.0)], PRICE, 15.0, 1.5, 1.5)
    assert d == 995.0
    assert s is None


def test_fvg_supply_above_pristine_uses_bottom_edge():
    d, s = _fvg_edges([("supply", 1010.0, 1005.0, 1.0)], PRICE, 15.0, 1.5, 1.5)
    assert s == 1005.0
    assert d is None


def test_fvg_penetration_shifts_edge_inward():
    # Demand [990,1000] half-eaten (health 0.5) → edge = 1000 − 0.5×10 = 995 (deeper than top).
    d, _ = _fvg_edges([("demand", 1000.0, 990.0, 0.5)], PRICE, 15.0, 1.5, 1.5)
    assert d == 995.0


def test_fvg_nearest_demand_wins():
    zones = [("demand", 985.0, 980.0, 1.0), ("demand", 996.0, 992.0, 1.0)]
    d, _ = _fvg_edges(zones, PRICE, 15.0, 1.5, 1.5)
    assert d == 996.0  # nearer PRICE=1000 than 985


def test_fvg_beyond_proximity_excluded():
    d, _ = _fvg_edges([("demand", 980.0, 975.0, 1.0)], PRICE, 15.0, 1.5, 1.5)
    assert d is None  # edge 980 is 20 pts from price, beyond proximity 15


def test_fvg_zero_weight_skips_side():
    zones = [("demand", 995.0, 990.0, 1.0), ("supply", 1010.0, 1005.0, 1.0)]
    d, s = _fvg_edges(zones, PRICE, 15.0, w_demand=0.0, w_supply=1.5)
    assert d is None
    assert s == 1005.0


def test_fvg_wrong_side_excluded():
    # A demand zone whose upper edge sits ABOVE price does not vote long.
    d, _ = _fvg_edges([("demand", 1005.0, 1002.0, 1.0)], PRICE, 15.0, 1.5, 1.5)
    assert d is None


# --- Approach gate: rolling swing extremes + the N-pt approach-into-level requirement ---


def test_update_swing_seeds_on_first_tick():
    assert _update_swing(None, None, 1000.0, 100.0) == (1000.0, 1000.0)


def test_update_swing_extends_running_extremes():
    # Rising then a lower low, no full reversal → extremes just extend.
    hi, lo = _update_swing(1000.0, 1000.0, 1030.0, 100.0)  # up 30
    assert (hi, lo) == (1030.0, 1000.0)
    hi, lo = _update_swing(hi, lo, 980.0, 100.0)  # down 20 below the low
    assert (hi, lo) == (1030.0, 980.0)


def test_update_swing_reversal_collapses_opposite_extreme():
    # From a swing high of 1100 (recent low 1050), a fall of ≥100 to 1000 confirms a down-leg →
    # swing_lo resets to price so a later up-approach measures from this bottom, not a stale low,
    # while the swing high (the down-approach reference) is preserved.
    hi, lo = _update_swing(1100.0, 1050.0, 1000.0, 100.0)  # fell 100 from the high
    assert lo == 1000.0  # opposite extreme collapsed
    assert hi == 1100.0  # the down-approach reference is preserved


def test_approach_gate_off_when_zero():
    assert _approach_met(None, None, 1000.0, 1, 0.0) is True


def test_approach_long_needs_fall_from_swing_high():
    # Long (support below): needs price to have fallen `approach` from the swing high.
    assert _approach_met(1100.0, 1000.0, 1000.0, 1, 100.0) is True  # fell exactly 100
    assert _approach_met(1050.0, 1000.0, 1000.0, 1, 100.0) is False  # only fell 50


def test_approach_short_needs_rise_from_swing_low():
    # Short (resistance above): needs price to have risen `approach` from the swing low.
    assert _approach_met(1000.0, 900.0, 1000.0, -1, 100.0) is True  # rose exactly 100
    assert _approach_met(1000.0, 960.0, 1000.0, -1, 100.0) is False  # only rose 40


def test_approach_none_direction_never_met():
    assert _approach_met(1100.0, 900.0, 1000.0, 0, 100.0) is False


def test_approach_unseeded_extremes_not_met():
    assert _approach_met(None, None, 1000.0, 1, 100.0) is False


# --- Per-session per-zone dedup (price-zone + direction) -------------------------------


def test_zone_dedup_suppresses_same_direction_within_band():
    fired = [(1, 20150.0)]
    assert _zone_already_fired(fired, 20158.0, 1, 15.0) is True  # within 15 pts, same dir


def test_zone_dedup_allows_new_zone():
    fired = [(1, 20150.0)]
    assert _zone_already_fired(fired, 20080.0, 1, 15.0) is False  # 70 pts away → new zone


def test_zone_dedup_is_direction_specific():
    fired = [(1, 20150.0)]  # a long fired here
    assert _zone_already_fired(fired, 20150.0, -1, 15.0) is False  # a short at the same price fires


def test_zone_dedup_empty_never_suppresses():
    assert _zone_already_fired([], 20150.0, 1, 15.0) is False


# --- Session key (RTH/ON boundary that resets swing + dedup state) --------------------

_PT = ZoneInfo("America/Los_Angeles")


def test_session_key_rth_window():
    # 09:00 PT on a weekday → RTH, labeled by the calendar date.
    dt = datetime(2026, 7, 8, 9, 0, tzinfo=_PT).astimezone(timezone.utc)
    assert _session_key(dt) == (date(2026, 7, 8), "RTH")


def test_session_key_evening_on_labels_next_day():
    # 14:00 PT (after the 13:00 close) → ON session feeding the next trading date.
    dt = datetime(2026, 7, 8, 14, 0, tzinfo=_PT).astimezone(timezone.utc)
    assert _session_key(dt) == (date(2026, 7, 9), "ON")


def test_session_key_overnight_stable_across_midnight():
    # 02:00 PT the next morning is the SAME ON session as the prior evening.
    dt = datetime(2026, 7, 9, 2, 0, tzinfo=_PT).astimezone(timezone.utc)
    assert _session_key(dt) == (date(2026, 7, 9), "ON")
