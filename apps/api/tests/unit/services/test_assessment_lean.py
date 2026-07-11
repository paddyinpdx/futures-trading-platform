"""Unit tests for compute_lean — the transparent TAKE/WAIT-FOR/PASS rules.

The lean organizes factor states into a heads-up; it is NOT a predictive score and
the engine never consumes it. Rules read factor states by key and tolerate a growing
factor set (absent timing factors read as "ready", never blocking a lean).
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from schemas.assessment import AssessmentFactor
from services.assessment._lean import _confidence, compute_lean


def _f(key: str, state: str, group: str = "setup") -> AssessmentFactor:
    return AssessmentFactor(group=group, key=key, label=key, state=state, verdict="", detail="")


# --- _confidence -----------------------------------------------------------


def test_confidence_mixed_is_low():
    assert _confidence(n_pos=2, n_neg=1) == "low"


def test_confidence_strong_agreement_is_high():
    assert _confidence(n_pos=3, n_neg=0) == "high"
    assert _confidence(n_pos=0, n_neg=3) == "high"


def test_confidence_default_medium():
    assert _confidence(n_pos=1, n_neg=0) == "medium"


# --- compute_lean ----------------------------------------------------------


def test_take_when_setup_and_timing_ready():
    factors = [
        _f("confluence", "pos"),
        _f("dynamic_mean", "pos"),
        _f("session", "pos", group="timing"),
    ]
    lean = compute_lean("long", factors)
    assert lean.verdict == "TAKE"


def test_pass_when_confluence_against_and_nothing_supports():
    factors = [
        _f("confluence", "neg"),
        _f("dynamic_mean", "warn"),
    ]
    lean = compute_lean("long", factors)
    assert lean.verdict == "PASS"


def test_pass_when_no_setup_support():
    factors = [
        _f("confluence", "warn"),
        _f("dynamic_mean", "warn"),
    ]
    lean = compute_lean("long", factors)
    assert lean.verdict == "PASS"


def test_dead_window_caps_setup_at_wait():
    factors = [
        _f("confluence", "pos"),
        _f("session", "neg", group="timing"),
    ]
    lean = compute_lean("long", factors)
    assert lean.verdict == "WAIT-FOR"


def test_setup_but_negative_present_is_wait():
    # A supporting setup with a blocking negative (not dead-window) → WAIT-FOR, not TAKE.
    factors = [
        _f("confluence", "pos"),
        _f("overlays", "neg", group="agreement"),
    ]
    lean = compute_lean("long", factors)
    assert lean.verdict == "WAIT-FOR"


def test_dynamic_mean_alone_supports_setup():
    # No structural confluence but dynamic-mean supports → still a setup (WAIT-FOR/TAKE, not PASS).
    factors = [
        _f("confluence", "warn"),
        _f("dynamic_mean", "pos"),
        _f("session", "pos", group="timing"),
    ]
    lean = compute_lean("long", factors)
    assert lean.verdict == "TAKE"


# --- required-gate (light weighting) ---------------------------------------


def test_required_factor_not_positive_caps_take_to_wait():
    # Would be a TAKE, but overlays (required) is only warn → capped at WAIT-FOR.
    factors = [
        _f("confluence", "pos"),
        _f("dynamic_mean", "pos"),
        _f("session", "pos", group="timing"),
        _f("overlays", "warn", group="agreement"),
    ]
    assert compute_lean("long", factors).verdict == "TAKE"
    capped = compute_lean("long", factors, required=frozenset({"overlays"}))
    assert capped.verdict == "WAIT-FOR"
    assert "required" in capped.rationale


def test_required_factor_positive_still_takes():
    factors = [
        _f("confluence", "pos"),
        _f("dynamic_mean", "pos"),
        _f("session", "pos", group="timing"),
    ]
    assert compute_lean("long", factors, required=frozenset({"confluence"})).verdict == "TAKE"


def test_required_gate_does_not_upgrade_a_pass():
    # A required gate only ever caps a TAKE; it never rescues or worsens a PASS.
    factors = [_f("confluence", "neg"), _f("dynamic_mean", "warn")]
    lean = compute_lean("long", factors, required=frozenset({"confluence"}))
    assert lean.verdict == "PASS"
