"""
Unit tests for the pure confluence scoring (score_confluence).

Covers signed approach-side vote netting, per-source cap, RSI/TRC overlays,
grading, direction, and the alert-direction filter. No DB / I/O.
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from schemas.confluence import ConfluenceConfig
from subscribers.confluence_detector_subscriber import _dedup_rvw_levels, score_confluence


def _cfg(**over) -> ConfluenceConfig:
    return ConfluenceConfig(**over)


PRICE = 1000.0


def test_support_below_votes_long():
    # Three distinct sources with a level just below price → +3 net, LONG.
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    assert s.net == 3
    assert s.setup_dir == 1
    assert s.dir_word == "LONG"
    assert s.grade == "B+"  # total 3


def test_resistance_above_votes_short():
    levels = [("KDL", 1005.0), ("VPL", 1004.0), ("MA", 1003.0)]
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    assert s.net == -3
    assert s.setup_dir == -1
    assert s.dir_word == "SHORT"


def test_opposing_votes_cancel():
    # Two long sources, two short sources → net 0, no direction, grade B.
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 1005.0), ("RVW", 1004.0)]
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    assert s.net == 0
    assert s.setup_dir == 0
    assert s.grade == "B"
    assert not s.should_fire


def test_per_source_cap_limits_dense_stack():
    # One source with 5 levels below price, cap 3 → vote capped at +3.
    levels = [("MA", 999.0), ("MA", 998.0), ("MA", 997.0), ("MA", 996.0), ("MA", 995.0)]
    s = score_confluence(PRICE, levels, _cfg(per_source_vote_cap=3), rsi_dir=0, trc_dir=0)
    assert s.net == 3


def test_rsi_agree_adds_one():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # net +3
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=1, trc_dir=0)
    assert s.total == 4  # 3 + 1
    assert s.grade == "A"
    assert s.rsi_signed == 1


def test_rsi_conflict_subtracts_one():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # net +3 (long)
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=-1, trc_dir=0)
    assert s.rsi_signed == -1
    assert s.total == 2
    assert s.conflict is True


def test_rsi_provides_direction_when_levels_tie():
    levels = [("KDL", 995.0), ("MA", 1005.0)]  # net 0
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=1, trc_dir=0)
    assert s.setup_dir == 1
    assert s.rsi_signed == 1


def test_trc_counter_penalty():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # net +3 long
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=-1)
    assert s.trc_signed == -1
    assert s.total == 2


def test_trc_with_setup_no_penalty():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # net +3 long
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=1)
    assert s.trc_signed == 0
    assert s.total == 3


def test_aplus_grade():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0), ("RVW", 998.0)]  # net +4
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=1, trc_dir=0)  # +1 → 5
    assert s.grade == "A+"
    assert s.should_fire


def test_min_grade_filter():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]  # B+ total 3
    s = score_confluence(PRICE, levels, _cfg(min_grade="A"), rsi_dir=0, trc_dir=0)
    assert s.grade == "B+"
    assert s.should_fire is False


def test_alert_dir_filter_blocks_short():
    levels = [("KDL", 1005.0), ("VPL", 1004.0), ("MA", 1003.0)]  # short B+
    s = score_confluence(PRICE, levels, _cfg(alert_dir="Long only"), rsi_dir=0, trc_dir=0)
    assert s.setup_dir == -1
    assert s.should_fire is False


def test_vwap_required_blocks_without_rvw():
    # net +3 B+ but no RVW on the setup side → blocked, reason flagged.
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]
    s = score_confluence(PRICE, levels, _cfg(min_grade="B+"), rsi_dir=0, trc_dir=0)
    assert s.grade == "B+"
    assert s.should_fire is False
    assert s.vwap_required_unmet is True


def test_vwap_required_allows_with_rvw_on_setup_side():
    levels = [("RVW", 995.0), ("VPL", 996.0)]  # net +2 long, RVW long
    s = score_confluence(PRICE, levels, _cfg(grade_bplus=2), rsi_dir=0, trc_dir=0)
    assert s.should_fire is True
    assert s.vwap_required_unmet is False


def test_vwap_required_ignores_opposing_rvw():
    # RVW resists above (short vote) while setup is long → doesn't satisfy the requirement.
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 994.0), ("RVW", 1005.0)]
    s = score_confluence(PRICE, levels, _cfg(min_grade="B"), rsi_dir=0, trc_dir=0)
    assert s.setup_dir == 1
    assert s.vwap_required_unmet is True
    assert s.should_fire is False


def test_vwap_requirement_off_allows_without_rvw():
    levels = [("KDL", 995.0), ("VPL", 996.0), ("MA", 997.0)]
    s = score_confluence(PRICE, levels, _cfg(require_vwap_for_grade=False), rsi_dir=0, trc_dir=0)
    assert s.should_fire is True
    assert s.vwap_required_unmet is False


def test_contributing_records_sources():
    levels = [("KDL", 995.0), ("MA", 1005.0)]
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    by_src = {c["source"]: c for c in s.contributing}
    assert by_src["KDL"]["side"] == "long"
    assert by_src["MA"]["side"] == "short"


# --- _dedup_rvw_levels (per-anchor + overlap collapse + daily-anchor swap) -------------


def test_dedup_one_level_per_anchor_keeps_nearest():
    # Monthly base + both bands all near price → a single survivor, the one nearest price.
    rows = [
        ("rvw_m", "Monthly VWAP", 992.0),
        ("rvw_m_u1", "Monthly VWAP +1σ", 1008.0),
        ("rvw_m_l1", "Monthly VWAP -1σ", 998.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=0.0, in_alt_window=False)
    assert out == [("Monthly VWAP -1σ", 998.0)]


def test_dedup_distinct_anchors_survive_when_not_overlapping():
    rows = [
        ("rvw_d", "Daily VWAP", 998.0),
        ("rvw_w", "Weekly VWAP", 980.0),
        ("rvw_m", "Monthly VWAP", 1020.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=5.0, in_alt_window=False)
    assert {label for label, _ in out} == {"Daily VWAP", "Weekly VWAP", "Monthly VWAP"}


def test_dedup_overlapping_anchors_collapse_to_nearest():
    # Weekly ≈ daily just after a weekly reset — within cluster width → one vote.
    rows = [
        ("rvw_d", "Daily VWAP", 997.0),
        ("rvw_w", "Weekly VWAP", 999.0),
        ("rvw_m", "Monthly VWAP", 1020.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=5.0, in_alt_window=False)
    labels = {label for label, _ in out}
    assert "Monthly VWAP" in labels
    assert labels & {"Daily VWAP", "Weekly VWAP"} == {"Weekly VWAP"}  # nearer of the pair
    assert len(out) == 2


def test_dedup_daily_swap_out_of_window_uses_2100_anchor():
    rows = [
        ("rvw_d", "Daily VWAP", 998.0),
        ("rvw_dalt", "Daily VWAP (15:00)", 995.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=0.0, in_alt_window=False)
    assert out == [("Daily VWAP", 998.0)]


def test_dedup_daily_swap_in_window_uses_1500_anchor():
    rows = [
        ("rvw_d", "Daily VWAP", 998.0),
        ("rvw_dalt", "Daily VWAP (15:00)", 995.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=0.0, in_alt_window=True)
    assert out == [("Daily VWAP (15:00)", 995.0)]


def test_dedup_daily_swap_bands_follow_the_selected_anchor():
    # In window, the 21:00 daily AND its bands drop; only the 15:00 anchor survives.
    rows = [
        ("rvw_d", "Daily VWAP", 999.0),
        ("rvw_d_u1", "Daily VWAP +1σ", 1001.0),
        ("rvw_dalt", "Daily VWAP (15:00)", 990.0),
    ]
    out = _dedup_rvw_levels(rows, PRICE, cluster_pts=0.0, in_alt_window=True)
    assert out == [("Daily VWAP (15:00)", 990.0)]
