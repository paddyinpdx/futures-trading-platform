"""
Unit tests for the pure confluence scoring (score_confluence).

Covers signed approach-side vote netting, per-source cap, RSI/TRC overlays,
grading, direction, and the alert-direction filter. No DB / I/O.
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from schemas.confluence import ConfluenceConfig
from subscribers.confluence_detector_subscriber import score_confluence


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


def test_contributing_records_sources():
    levels = [("KDL", 995.0), ("MA", 1005.0)]
    s = score_confluence(PRICE, levels, _cfg(), rsi_dir=0, trc_dir=0)
    by_src = {c["source"]: c for c in s.contributing}
    assert by_src["KDL"]["side"] == "long"
    assert by_src["MA"]["side"] == "short"
