"""Pure factor scoring for the trade-setup assessment — no I/O.

Each factor takes already-gathered facts and returns one AssessmentFactor (state +
verdict word + evidence detail). The proposed direction sets the "side" every factor
is judged against: a long is supported by support/confluence below, a rising mean,
overlays pointing up; a short by the mirror. Distances are in points
([[feedback_report_in_points]]).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from schemas.assessment import AssessmentFactor, Direction, FactorState

# The MAs + VWAP read as the "dynamic mean"; everything else in the confluence book is
# static/structural. Splitting them keeps the two reads legible (mockup's Setup group).
DYNAMIC_MEAN_SOURCES = frozenset({"IMA", "RVW", "2DVW"})


def side_of(direction: Direction) -> int:
    return 1 if direction == "long" else -1


def signed_bias(text: Optional[str]) -> int:
    """Map an alert/overlay direction word to a signed vote (+1 up, -1 down, 0 unknown)."""
    if not text:
        return 0
    t = text.strip().lower()
    if t in ("bullish", "up", "long", "1", "+1", "rising"):
        return 1
    if t in ("bearish", "down", "short", "-1", "falling"):
        return -1
    return 0


def _state(aligned: float, pos_thr: float) -> FactorState:
    """pos when the aligned signal clears the threshold, neg when it opposes, warn between."""
    if aligned >= pos_thr:
        return "pos"
    if aligned < 0:
        return "neg"
    return "warn"


@dataclass(frozen=True)
class _SourceVote:
    source: str
    vote: float  # signed toward long (+) / short (−), per-source capped


@dataclass(frozen=True)
class GapInfo:
    fill_price: float
    direction: Optional[str]  # 'up' / 'down' / None


@dataclass(frozen=True)
class AlertHit:
    source: str
    dir: int  # +1 bullish / −1 bearish / 0 unknown
    label: str  # e.g. "FVGREV ↑ 07:12"


def _split_votes(contributing: list[_SourceVote], side: int) -> tuple[float, float]:
    """(structural aligned net, dynamic-mean aligned net) — vote × side so a positive result
    supports the proposed direction regardless of long/short."""
    structural = sum(v.vote for v in contributing if v.source not in DYNAMIC_MEAN_SOURCES)
    dynamic = sum(v.vote for v in contributing if v.source in DYNAMIC_MEAN_SOURCES)
    return structural * side, dynamic * side


def factor_confluence(
    direction: Direction, contributing: list[_SourceVote], grade: str, n_structural: int
) -> AssessmentFactor:
    """Static structural book (prior highs/lows, POC/VAH/VAL, FVG, daily MAs) on the setup side."""
    structural, _ = _split_votes(contributing, side_of(direction))
    verdict = "on-side" if structural > 0 else ("against" if structural < 0 else "neutral")
    grade_note = f" · grade {grade}" if structural > 0 and grade else ""
    detail = f"{structural:+.1f} net · {n_structural} struct on-side{grade_note}"
    return AssessmentFactor(
        group="setup",
        key="confluence",
        label="Confluence",
        state=_state(structural, 1.5),
        verdict=verdict,
        detail=detail,
    )


def factor_dynamic_mean(
    direction: Direction,
    contributing: list[_SourceVote],
    ma_notes: list[str],
    vwap_note: Optional[str],
) -> AssessmentFactor:
    """Price vs the trend/mean levels (intraday MAs + VWAP ±σ), with their slopes."""
    _, dynamic = _split_votes(contributing, side_of(direction))
    verdict = "supported" if dynamic > 0 else ("against" if dynamic < 0 else "neutral")
    bits = list(ma_notes)
    if vwap_note:
        bits.append(vwap_note)
    detail = f"{dynamic:+.1f} net · " + (" · ".join(bits) if bits else "no MA/VWAP on-side")
    return AssessmentFactor(
        group="setup",
        key="dynamic_mean",
        label="Dynamic mean",
        state=_state(dynamic, 0.75),
        verdict=verdict,
        detail=detail,
    )


def factor_gaps(
    direction: Direction, spot: Optional[float], gaps: list[GapInfo]
) -> AssessmentFactor:
    """Unfilled overnight gaps are magnets that never expire. A gap on the far side of the
    trade (long with a gap below / short with a gap above) is a headwind pull; none in the way
    is clear."""
    side = side_of(direction)
    against: Optional[tuple[float, float]] = None  # (fill_price, signed distance)
    for g in gaps:
        if spot is None:
            continue
        dist = g.fill_price - spot  # + above, − below
        pulls_against = (side == 1 and dist < 0) or (side == -1 and dist > 0)
        if pulls_against and (against is None or abs(dist) < abs(against[1])):
            against = (g.fill_price, dist)
    if against is None:
        return AssessmentFactor(
            group="setup",
            key="gaps",
            label="Gaps",
            state="pos",
            verdict="clear",
            detail="no open gap against",
        )
    fp, dist = against
    where = "below" if dist < 0 else "above"
    return AssessmentFactor(
        group="setup",
        key="gaps",
        label="Gaps",
        state="warn",
        verdict=f"magnet {where}",
        detail=f"open {fp:.0f} gap {dist:+.0f} pulls {'down' if dist < 0 else 'up'}",
    )


def factor_alerts(direction: Direction, hits: list[AlertHit]) -> AssessmentFactor:
    """Agreement: did other advisory/trade sources (FVGREV, FVGCBO, LRCTAG, HTFPVTSWP, EMATAG,
    CONF, PRTHFB) fire on the trade side recently, stay silent, or contradict it?"""
    side = side_of(direction)
    on_side = [h for h in hits if h.dir == side]
    against = [h for h in hits if h.dir == -side]
    state: FactorState
    if on_side and not against:
        state, verdict = "pos", "corroborated"
        detail = " · ".join(h.label for h in on_side)
    elif on_side and against:
        state, verdict = "warn", "mixed"
        detail = (
            "for: "
            + ", ".join(h.source for h in on_side)
            + " · against: "
            + ", ".join(h.source for h in against)
        )
    elif against:
        state, verdict = "neg", "contradicted"
        detail = " · ".join(h.label for h in against)
    else:
        state, verdict = "warn", "silent"
        detail = "no directional sources fired"
    return AssessmentFactor(
        group="agreement",
        key="alerts",
        label="Other alerts",
        state=state,
        verdict=verdict,
        detail=detail,
    )


def factor_overlays(
    direction: Direction,
    rsi_dir: int,
    trc_dir: int,
    rsi_prov: str,
    trc_prov: str,
) -> AssessmentFactor:
    """RSIDIR / TRCDIR agreement with the trade — folded into the confluence Σ, shown for
    legibility with provenance (live / reconstructed / unavailable)."""
    side = side_of(direction)
    agree = 0
    for d in (rsi_dir, trc_dir):
        if d != 0:
            agree += 1 if d == side else -1
    state: FactorState = "pos" if agree > 0 else ("neg" if agree < 0 else "warn")
    verdict = "agree" if agree > 0 else ("oppose" if agree < 0 else "neutral")

    def _one(name: str, d: int, prov: str) -> str:
        if prov == "unavailable":
            return f"{name} n/a"
        arrow = "↑" if d == 1 else ("↓" if d == -1 else "→")
        tag = " (recon)" if prov == "reconstructed" else ""
        return f"{name} {arrow}{tag}"

    detail = f"{_one('TRCDIR', trc_dir, trc_prov)}  {_one('RSIDIR', rsi_dir, rsi_prov)} · in confluence Σ"
    return AssessmentFactor(
        group="agreement",
        key="overlays",
        label="Overlays",
        state=state,
        verdict=verdict,
        detail=detail,
    )


def factor_approach(
    direction: Direction,
    spot: float,
    nearest_support: Optional[float],
    nearest_resistance: Optional[float],
    approached: bool,
    near_band: float,
) -> AssessmentFactor:
    """Timing readiness: is price AT the on-side level it would reverse against, having actually
    swung into it — or still extended away? A long reverses off support (below), a short off
    resistance (above). Never 'against' (neg): approach is a readiness gate, so not-ready = warn."""
    side = side_of(direction)
    onside = nearest_support if side == 1 else nearest_resistance
    side_word = "support" if side == 1 else "resistance"
    if onside is None:
        opp = nearest_resistance if side == 1 else nearest_support
        opp_word = "resistance" if side == 1 else "support"
        detail = (
            f"no {side_word} on side · {opp_word} {abs(opp - spot):.0f} pts away"
            if opp is not None
            else f"no structural {side_word} near"
        )
        return AssessmentFactor(
            group="timing",
            key="approach",
            label="Approach",
            state="warn",
            verdict="no level",
            detail=detail,
        )
    dist = abs(spot - onside)
    where = "above" if side == 1 else "below"
    if dist <= near_band and approached:
        return AssessmentFactor(
            group="timing",
            key="approach",
            label="Approach",
            state="pos",
            verdict="at level",
            detail=f"{dist:.0f} pts to {side_word}",
        )
    if dist <= near_band:
        return AssessmentFactor(
            group="timing",
            key="approach",
            label="Approach",
            state="warn",
            verdict="at level, no swing",
            detail=f"{dist:.0f} pts to {side_word} · no swing into it yet",
        )
    return AssessmentFactor(
        group="timing",
        key="approach",
        label="Approach",
        state="warn",
        verdict="approaching" if approached else "extended",
        detail=f"{dist:.0f} pts {where} {side_word}{'' if approached else ' · no approach'}",
    )


# Validated dead windows (PT), lose in BOTH backtest halves — see
# [[project_strong_trend_gauge_regime]] / moving-averages.pine entry gate.
_DEAD_WINDOWS_PT = (("02:30", "03:30"), ("10:00", "10:30"), ("11:00", "11:30"))
_FIRST_HOUR_PT = ("06:30", "07:30")
# Late-session policy toward the RTH close (verdicts the lean keys on): 12:30–12:45 trims
# confidence one notch (into-the-close, still tradable), 12:45→close offers no new setups.
_LATE_SESSION_PT = "12:30"
_NEAR_CLOSE_PT = "12:45"


def _hhmm(t: str) -> int:
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def factor_session(
    minute_of_day_pt: int, rth_open: Optional[int], rth_close: Optional[int]
) -> AssessmentFactor:
    """Session phase / known-dead-window read from the moment's PT time-of-day. The 'near close'
    and 'late session' verdicts drive the lean's late-session policy (see compute_lean)."""
    if rth_open is None or rth_close is None:
        return AssessmentFactor(
            group="timing",
            key="session",
            label="Session time",
            state="warn",
            verdict="holiday",
            detail="market closed (holiday/weekend)",
        )
    hh, mm = divmod(minute_of_day_pt, 60)
    clock = f"{hh:02d}:{mm:02d}"
    for lo, hi in _DEAD_WINDOWS_PT:
        if _hhmm(lo) <= minute_of_day_pt < _hhmm(hi):
            return AssessmentFactor(
                group="timing",
                key="session",
                label="Session time",
                state="neg",
                verdict="dead window",
                detail=f"{lo}–{hi} PT · low continuation in both BT halves",
            )
    # Closing stretch (normal 13:00-close days; inert on early-close days where 12:30+ is
    # already past the close). 12:45→close: no new setups. 12:30–12:45: confidence trimmed.
    if _hhmm(_NEAR_CLOSE_PT) <= minute_of_day_pt <= rth_close:
        return AssessmentFactor(
            group="timing",
            key="session",
            label="Session time",
            state="neg",
            verdict="near close",
            detail=f"{clock} PT · into the RTH close — no new setups",
        )
    if _hhmm(_LATE_SESSION_PT) <= minute_of_day_pt < min(_hhmm(_NEAR_CLOSE_PT), rth_close):
        return AssessmentFactor(
            group="timing",
            key="session",
            label="Session time",
            state="warn",
            verdict="late session",
            detail=f"{clock} PT · into the close — confidence trimmed",
        )
    if _hhmm(_FIRST_HOUR_PT[0]) <= minute_of_day_pt < _hhmm(_FIRST_HOUR_PT[1]):
        return AssessmentFactor(
            group="timing",
            key="session",
            label="Session time",
            state="pos",
            verdict="first hour",
            detail=f"{clock} PT · prime window",
        )
    in_rth = rth_open <= minute_of_day_pt < rth_close
    return AssessmentFactor(
        group="timing",
        key="session",
        label="Session time",
        state="warn",
        verdict="RTH" if in_rth else "overnight",
        detail=f"{clock} PT",
    )
