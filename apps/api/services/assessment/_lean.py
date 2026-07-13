"""Suggested lean from the factor states — transparent rules, NOT a predictive score.

It organizes evidence into a TAKE / WAIT-FOR / PASS heads-up for a human who makes the
real call ([[feedback_gates_rarely_work]], [[project_keryx_trade_companion]]). The engine
never consumes it. Rules read factor STATES by key and tolerate a growing factor set (a
missing timing factor doesn't block a lean).
"""

from __future__ import annotations

from typing import Optional

from schemas.assessment import AssessmentFactor, Direction, Lean


def _confidence(n_pos: int, n_neg: int) -> str:
    if n_pos and n_neg:
        return "low"  # genuinely mixed evidence
    if n_pos >= 3 and n_neg == 0:
        return "high"
    if n_neg >= 3 and n_pos == 0:
        return "high"
    return "medium"


def _downgrade(conf: str) -> str:
    return {"high": "medium", "medium": "low"}.get(conf, "low")


def compute_lean(
    direction: Direction,
    factors: list[AssessmentFactor],
    required: frozenset[str] = frozenset(),
) -> Lean:
    """The base rule-verdict, then the light weighting: a factor the operator marked REQUIRED
    can't be left un-confirmed on a TAKE. If the base says TAKE but any required (and enabled)
    factor isn't positive, cap to WAIT-FOR — the operator's 'never TAKE without X' gate."""
    base = _base_lean(direction, factors)
    if base.verdict != "TAKE" or not required:
        return base
    missing = [f.label for f in factors if f.key in required and f.state != "pos"]
    if not missing:
        return base
    return Lean(
        verdict="WAIT-FOR",
        confidence=base.confidence,
        rationale=f"{', '.join(missing)} marked required but not confirmed — holding at WAIT-FOR.",
    )


def _base_lean(direction: Direction, factors: list[AssessmentFactor]) -> Lean:
    by = {f.key: f for f in factors}

    def state(key: str) -> Optional[str]:
        f = by.get(key)
        return f.state if f else None

    sess = by.get("session")
    sess_verdict = sess.verdict if sess else None

    # Late-session policy. 12:45→RTH-close: offer no new setups (hard PASS). 12:30–12:45:
    # still tradable, but confidence is trimmed one notch below.
    if sess_verdict == "near close":
        return Lean(
            verdict="PASS",
            confidence="high",
            rationale="Into the RTH close (after 12:45 PT) — no new setups offered this late.",
        )

    n_pos = sum(1 for f in factors if f.state == "pos")
    n_neg = sum(1 for f in factors if f.state == "neg")
    conf = _confidence(n_pos, n_neg)
    if sess_verdict == "late session":
        conf = _downgrade(conf)

    setup_supports = state("confluence") == "pos" or state("dynamic_mean") == "pos"
    setup_against = state("confluence") == "neg"
    # Absent timing factors read as "ready" so the lean isn't blocked before they're built.
    approached = state("approach") in (None, "pos")
    triggered = state("trigger") in (None, "pos")
    timing_ready = approached and triggered
    dead_window = state("session") == "neg"

    # PASS — structural confluence points the other way and nothing on this side supports it.
    if setup_against and not setup_supports:
        return Lean(
            verdict="PASS",
            confidence=conf,
            rationale="Structural confluence is against the trade with nothing supporting this "
            "side — no edge here.",
        )

    # PASS — no setup at all (neither structural nor dynamic-mean supports the side).
    if not setup_supports and state("confluence") is not None:
        return Lean(
            verdict="PASS",
            confidence=conf,
            rationale="No confluence or trend-mean support on the trade side.",
        )

    # A dead session window caps a real setup at WAIT-FOR (never TAKE into it).
    if dead_window and setup_supports:
        return Lean(
            verdict="WAIT-FOR",
            confidence=conf,
            rationale="Support is present but this is a known low-continuation time window — "
            "wait for a better session phase.",
        )

    # TAKE — a setup with timing ready and no blocking negative.
    if setup_supports and timing_ready and n_neg == 0:
        return Lean(
            verdict="TAKE",
            confidence=conf,
            rationale="Confluence/trend-mean support the trade, timing is ready, and nothing "
            "material argues against it.",
        )

    # WAIT-FOR — a setup exists but timing isn't confirmed or a caveat stands.
    if setup_supports:
        why = (
            "price hasn't approached the level yet"
            if not approached
            else ("no reject/trigger has printed" if not triggered else "a caveat still stands")
        )
        return Lean(
            verdict="WAIT-FOR",
            confidence=conf,
            rationale=f"Support is present but {why} — wait before committing.",
        )

    return Lean(
        verdict="PASS",
        confidence=conf,
        rationale="Insufficient supporting evidence for the trade.",
    )
