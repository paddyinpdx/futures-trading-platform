"""Unit tests for the pure trade-setup assessment factors + lean rules.

No DB / I/O — every factor takes already-gathered facts and returns one
AssessmentFactor; compute_lean maps factor states to a TAKE/WAIT-FOR/PASS heads-up.
Design: plans/native-trade-setup-assessment.md.
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from services.assessment._factors import (
    AlertHit,
    GapInfo,
    _SourceVote,
    _split_votes,
    factor_alerts,
    factor_approach,
    factor_confluence,
    factor_dynamic_mean,
    factor_gaps,
    factor_overlays,
    factor_session,
    side_of,
    signed_bias,
)


def _hhmm(clock: str) -> int:
    h, m = clock.split(":")
    return int(h) * 60 + int(m)


# --- side_of / signed_bias -------------------------------------------------


def test_side_of():
    assert side_of("long") == 1
    assert side_of("short") == -1


@pytest.mark.parametrize(
    "text,expected",
    [
        ("bullish", 1),
        ("UP", 1),
        ("rising", 1),
        ("bearish", -1),
        ("down", -1),
        ("falling", -1),
        (None, 0),
        ("", 0),
        ("sideways", 0),
    ],
)
def test_signed_bias(text, expected):
    assert signed_bias(text) == expected


# --- _split_votes ----------------------------------------------------------


def test_split_votes_separates_structural_from_dynamic():
    votes = [
        _SourceVote("KDL", 2.0),  # structural
        _SourceVote("VPL", 1.0),  # structural
        _SourceVote("RVW", 0.5),  # dynamic mean
        _SourceVote("IMA", 1.5),  # dynamic mean
    ]
    structural, dynamic = _split_votes(votes, side=1)
    assert structural == pytest.approx(3.0)
    assert dynamic == pytest.approx(2.0)


def test_split_votes_side_flips_sign():
    votes = [_SourceVote("KDL", 2.0), _SourceVote("RVW", 1.0)]
    s_long, d_long = _split_votes(votes, side=1)
    s_short, d_short = _split_votes(votes, side=-1)
    assert s_long == -s_short
    assert d_long == -d_short


# --- factor_confluence -----------------------------------------------------


def test_confluence_on_side_is_pos():
    f = factor_confluence("long", [_SourceVote("KDL", 2.0)], grade="B", n_structural=2)
    assert f.state == "pos"
    assert f.verdict == "on-side"
    assert "grade B" in f.detail


def test_confluence_against_is_neg():
    # A long facing support-below votes flipped negative => structural against.
    f = factor_confluence("long", [_SourceVote("KDL", -2.0)], grade="", n_structural=0)
    assert f.state == "neg"
    assert f.verdict == "against"


def test_confluence_neutral_when_no_structural():
    f = factor_confluence("long", [_SourceVote("RVW", 3.0)], grade="A", n_structural=0)
    # RVW is dynamic-mean, not structural — the confluence factor sees 0.
    assert f.verdict == "neutral"


# --- factor_dynamic_mean ---------------------------------------------------


def test_dynamic_mean_supported():
    f = factor_dynamic_mean("long", [_SourceVote("IMA", 1.5)], ["above 5m 8 EMA↑"], "VWAP daily↑")
    assert f.state == "pos"
    assert f.verdict == "supported"
    assert "VWAP daily↑" in f.detail


def test_dynamic_mean_none_on_side():
    f = factor_dynamic_mean("long", [], [], None)
    assert f.verdict == "neutral"
    assert "no MA/VWAP on-side" in f.detail


# --- factor_gaps -----------------------------------------------------------


def test_gaps_clear_when_none_against():
    # long, gap above (in the trade's favor) → not a headwind → clear
    f = factor_gaps("long", spot=20000.0, gaps=[GapInfo(fill_price=20100.0, direction="down")])
    assert f.state == "pos"
    assert f.verdict == "clear"


def test_gaps_magnet_below_for_long():
    f = factor_gaps("long", spot=20000.0, gaps=[GapInfo(fill_price=19900.0, direction="up")])
    assert f.state == "warn"
    assert "below" in f.verdict


def test_gaps_picks_nearest_against():
    gaps = [
        GapInfo(fill_price=19500.0, direction="up"),
        GapInfo(fill_price=19950.0, direction="up"),  # nearer
    ]
    f = factor_gaps("long", spot=20000.0, gaps=gaps)
    assert "19950" in f.detail


def test_gaps_no_spot_is_clear():
    f = factor_gaps("long", spot=None, gaps=[GapInfo(fill_price=19900.0, direction="up")])
    assert f.verdict == "clear"


# --- factor_approach -------------------------------------------------------


def test_approach_at_level_and_swung_is_pos():
    # long, support 4 pts below, price swung into it → at level
    f = factor_approach(
        "long",
        spot=20004.0,
        nearest_support=20000.0,
        nearest_resistance=20100.0,
        approached=True,
        near_band=10.0,
    )
    assert f.state == "pos"
    assert f.verdict == "at level"


def test_approach_at_level_no_swing_is_warn():
    f = factor_approach(
        "long",
        spot=20004.0,
        nearest_support=20000.0,
        nearest_resistance=20100.0,
        approached=False,
        near_band=10.0,
    )
    assert f.state == "warn"
    assert f.verdict == "at level, no swing"


def test_approach_extended_no_swing():
    f = factor_approach(
        "long",
        spot=20060.0,
        nearest_support=20000.0,
        nearest_resistance=20200.0,
        approached=False,
        near_band=10.0,
    )
    assert f.state == "warn"
    assert f.verdict == "extended"
    assert "no approach" in f.detail


def test_approach_extended_but_approaching():
    f = factor_approach(
        "long",
        spot=20060.0,
        nearest_support=20000.0,
        nearest_resistance=20200.0,
        approached=True,
        near_band=10.0,
    )
    assert f.verdict == "approaching"


def test_approach_no_onside_level_reports_opposite():
    # long with no support below, only resistance above
    f = factor_approach(
        "long",
        spot=20000.0,
        nearest_support=None,
        nearest_resistance=20090.0,
        approached=False,
        near_band=10.0,
    )
    assert f.verdict == "no level"
    assert "resistance 90 pts away" in f.detail


def test_approach_short_uses_resistance():
    f = factor_approach(
        "short",
        spot=19996.0,
        nearest_support=19900.0,
        nearest_resistance=20000.0,
        approached=True,
        near_band=10.0,
    )
    assert f.state == "pos"
    assert "resistance" in f.detail


# --- factor_alerts ---------------------------------------------------------


def test_alerts_corroborated():
    hits = [AlertHit("FVGREV", 1, "FVGREV ↑ 07:12"), AlertHit("LRCTAG", 1, "LRCTAG ↑ 07:08")]
    f = factor_alerts("long", hits)
    assert f.state == "pos"
    assert f.verdict == "corroborated"
    assert "FVGREV" in f.detail


def test_alerts_contradicted():
    f = factor_alerts("long", [AlertHit("FVGREV", -1, "FVGREV ↓ 07:12")])
    assert f.state == "neg"
    assert f.verdict == "contradicted"


def test_alerts_mixed():
    hits = [AlertHit("FVGREV", 1, "FVGREV ↑ 07:12"), AlertHit("LRCTAG", -1, "LRCTAG ↓ 07:08")]
    f = factor_alerts("long", hits)
    assert f.state == "warn"
    assert f.verdict == "mixed"


def test_alerts_silent():
    f = factor_alerts("long", [])
    assert f.state == "warn"
    assert f.verdict == "silent"


# --- factor_overlays -------------------------------------------------------


def test_overlays_agree():
    f = factor_overlays("long", rsi_dir=1, trc_dir=1, rsi_prov="live", trc_prov="live")
    assert f.state == "pos"
    assert f.verdict == "agree"


def test_overlays_oppose():
    f = factor_overlays("long", rsi_dir=-1, trc_dir=-1, rsi_prov="live", trc_prov="live")
    assert f.state == "neg"
    assert f.verdict == "oppose"


def test_overlays_unavailable_shows_na():
    f = factor_overlays(
        "long", rsi_dir=0, trc_dir=0, rsi_prov="unavailable", trc_prov="unavailable"
    )
    assert f.state == "warn"
    assert "n/a" in f.detail


def test_overlays_reconstructed_tag():
    f = factor_overlays(
        "short", rsi_dir=0, trc_dir=-1, rsi_prov="unavailable", trc_prov="reconstructed"
    )
    assert "(recon)" in f.detail
    assert f.verdict == "agree"  # trc -1 aligns with short


# --- factor_session --------------------------------------------------------


def test_session_dead_window_is_neg():
    f = factor_session(_hhmm("10:15"), rth_open=_hhmm("06:30"), rth_close=_hhmm("13:00"))
    assert f.state == "neg"
    assert f.verdict == "dead window"


def test_session_first_hour_is_pos():
    f = factor_session(_hhmm("06:45"), rth_open=_hhmm("06:30"), rth_close=_hhmm("13:00"))
    assert f.state == "pos"
    assert f.verdict == "first hour"


def test_session_rth_midday_is_warn():
    f = factor_session(_hhmm("08:30"), rth_open=_hhmm("06:30"), rth_close=_hhmm("13:00"))
    assert f.state == "warn"
    assert f.verdict == "RTH"


def test_session_good_vol_window_before_1230_is_rth():
    # 12:00–12:30 is a normal (offered) window, not late/near-close.
    f = factor_session(_hhmm("12:25"), rth_open=_hhmm("06:30"), rth_close=_hhmm("13:00"))
    assert f.verdict == "RTH"


def test_session_late_window_is_warn_trimmed():
    f = factor_session(_hhmm("12:35"), rth_open=_hhmm("06:30"), rth_close=_hhmm("13:00"))
    assert f.state == "warn"
    assert f.verdict == "late session"


def test_session_near_close_is_neg():
    f = factor_session(_hhmm("12:50"), rth_open=_hhmm("06:30"), rth_close=_hhmm("13:00"))
    assert f.state == "neg"
    assert f.verdict == "near close"


def test_session_close_bar_is_near_close():
    # The 13:00 bar itself (== rth_close) is inside the no-setups stretch.
    f = factor_session(_hhmm("13:00"), rth_open=_hhmm("06:30"), rth_close=_hhmm("13:00"))
    assert f.verdict == "near close"


def test_session_early_close_day_no_false_late_window():
    # On a 10:00-close day, 12:35 is well past the close → overnight, not "late session".
    f = factor_session(_hhmm("12:35"), rth_open=_hhmm("06:30"), rth_close=_hhmm("10:00"))
    assert f.verdict == "overnight"


def test_session_holiday():
    f = factor_session(_hhmm("08:30"), rth_open=None, rth_close=None)
    assert f.verdict == "holiday"


def test_session_overnight():
    f = factor_session(_hhmm("22:00"), rth_open=_hhmm("06:30"), rth_close=_hhmm("13:00"))
    assert f.verdict == "overnight"
