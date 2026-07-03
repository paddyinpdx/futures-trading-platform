"""
Unit tests for the Prior-RTH Failed Breakout detector's pure logic — the per-side
formation scan (`_detect_side`) and the tick→5m OHLC aggregation. No DB / I/O.

Mirrors the sniff (scripts/analysis/prev_rth_high_low_reclaim_failure.py): take-out
(run-in ≥ min_move) → held ≥ min_hold → reclaim before the split.
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from datetime import datetime, timezone

from schemas.scenarios import PriorRthFailedBreakoutConfig
from subscribers.scenario_detector_subscriber import (
    _Bar,
    _aggregate_completed_bars,
    _detect_side,
)


def _cfg(**over) -> PriorRthFailedBreakoutConfig:
    base = dict(
        ticker="both",
        rth_level="both",
        takeout_mode="wick",
        min_move_mes_pts=25.0,
        min_move_mnq_pts=100.0,
        run_start_pt="05:30",
        min_hold_bars=1,
        split_pt="08:00",
        break_buffer_pts=0.0,
        cooldown_min=0,
    )
    base.update(over)
    return PriorRthFailedBreakoutConfig(**base)


def _bar(minute: int, o: float, h: float, l: float, c: float) -> _Bar:
    return _Bar(minute, o, h, l, c)


# 05:30 = 330, 06:30 (RTH open) = 390, 08:00 (split) = 480.
def _high_trap_bars(level: float) -> list[_Bar]:
    """A bull trap around `level`: pre-market run-up from far below, a wick beyond the
    level at the open, then a reclaim (close back inside) — all before the split."""
    return [
        _bar(330, level - 40, level - 38, level - 42, level - 39),  # pre-market low anchor
        _bar(360, level - 20, level - 5, level - 22, level - 6),  # run-up into the level
        _bar(390, level - 4, level + 6, level - 5, level - 3),  # RTH open: WICK beyond, closes back
        _bar(395, level - 3, level - 1, level - 10, level - 8),  # reclaim confirmed (inside)
        _bar(400, level - 8, level - 6, level - 15, level - 12),
    ]


def test_high_trap_fires_on_wick_sweep():
    level = 7120.0
    f = _detect_side(
        _high_trap_bars(level),
        level,
        is_high=True,
        cfg=_cfg(),
        split_min=480,
        run_start_min=330,
        min_move=25.0,
    )
    assert f is not None
    assert f.side == "high"
    assert f.take_out_min == 390
    assert f.reclaim_min == 395
    assert f.run_pts >= 25.0  # from the pre-market extreme (~level-42) up to the poke (~level+6)


def test_high_trap_no_fire_when_run_in_too_small():
    """Same shape but the pre-market leg is shallow → run-in under min_move → no formation."""
    level = 7120.0
    bars = [
        _bar(360, level - 8, level - 4, level - 9, level - 5),  # only ~10pt run-in
        _bar(390, level - 4, level + 6, level - 5, level - 3),
        _bar(395, level - 3, level - 1, level - 10, level - 8),
    ]
    assert (
        _detect_side(
            bars, level, is_high=True, cfg=_cfg(), split_min=480, run_start_min=330, min_move=25.0
        )
        is None
    )


def test_close_mode_requires_close_beyond_not_just_wick():
    """A mere wick beyond (close stays inside) does NOT count in close mode."""
    level = 7120.0
    bars = _high_trap_bars(level)  # the 390 bar only WICKS beyond (closes inside)
    assert (
        _detect_side(
            bars,
            level,
            is_high=True,
            cfg=_cfg(takeout_mode="close"),
            split_min=480,
            run_start_min=330,
            min_move=25.0,
        )
        is None
    )


def test_no_fire_without_reclaim_before_split():
    """Took out and held beyond, but never closed back inside before the split → no fire."""
    level = 7120.0
    bars = [
        _bar(360, level - 30, level - 10, level - 32, level - 12),
        _bar(390, level - 4, level + 8, level - 5, level + 5),  # closes BEYOND, stays out
        _bar(395, level + 5, level + 9, level + 2, level + 7),
    ]
    assert (
        _detect_side(
            bars,
            level,
            is_high=True,
            cfg=_cfg(takeout_mode="close"),
            split_min=480,
            run_start_min=330,
            min_move=25.0,
        )
        is None
    )


def test_low_trap_fires_and_is_bullish_side():
    level = 7000.0
    bars = [
        _bar(330, level + 40, level + 42, level + 38, level + 39),
        _bar(360, level + 20, level + 22, level + 5, level + 6),
        _bar(390, level + 4, level + 5, level - 6, level + 3),  # wick below, closes back
        _bar(395, level + 3, level + 10, level + 1, level + 8),  # reclaim
    ]
    f = _detect_side(
        bars, level, is_high=False, cfg=_cfg(), split_min=480, run_start_min=330, min_move=25.0
    )
    assert f is not None and f.side == "low"


def test_min_hold_two_bars_requires_two_beyond():
    level = 7120.0
    bars = _high_trap_bars(level)  # only one bar (390) poked beyond
    assert (
        _detect_side(
            bars,
            level,
            is_high=True,
            cfg=_cfg(min_hold_bars=2),
            split_min=480,
            run_start_min=330,
            min_move=25.0,
        )
        is None
    )


def _pt(hour: int, minute: int, sec: int = 0) -> datetime:
    # 07:00 PT ≈ 14:00 UTC (PST, no DST edge here) — aggregation only needs relative buckets,
    # and to_pt converts consistently; use a fixed UTC that maps into the PT morning.
    return datetime(2026, 1, 15, 8 + hour, minute, sec, tzinfo=timezone.utc)


def test_aggregate_folds_ticks_into_ohlc_and_excludes_in_progress():
    # Two completed 5m buckets worth of ticks in one PT hour bucket, plus an in-progress one.
    ticks = [
        (_pt(0, 0), 100.0),
        (_pt(0, 2), 105.0),
        (_pt(0, 4), 98.0),  # bucket A close
        (_pt(0, 5), 101.0),
        (_pt(0, 9), 103.0),  # bucket B close
        (_pt(0, 10), 110.0),  # bucket C — in progress, excluded
    ]
    from subscribers.scenario_detector_subscriber import _bucket_of, _minute_of_day_pt

    in_progress = _bucket_of(_minute_of_day_pt(_pt(0, 10)))
    bars = _aggregate_completed_bars(ticks, exclude_bucket=in_progress)
    assert len(bars) == 2
    a, b = bars
    assert (a.o, a.h, a.l, a.c) == (100.0, 105.0, 98.0, 98.0)
    assert (b.o, b.h, b.l, b.c) == (101.0, 103.0, 101.0, 103.0)
