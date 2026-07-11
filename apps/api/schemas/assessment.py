"""Native trade-setup assessment — the on-demand "how's this look?" report.

An ADVISORY, computed-not-stored view: pick a direction (and optionally a past
moment) and get a structured scorecard of evidence per instrument, organized into
the three questions a discretionary trader asks — is there a setup, is now the
moment, does anything else agree — plus a suggested lean. It never gates a trade
and the engine never consumes it. Design: plans/native-trade-setup-assessment.md.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

Direction = Literal["long", "short"]
# A factor's alignment with the proposed direction: supports / mixed / against.
FactorState = Literal["pos", "warn", "neg"]
# The three decision questions the scorecard groups factors under.
FactorGroup = Literal["setup", "timing", "agreement"]
LeanVerdict = Literal["TAKE", "WAIT-FOR", "PASS"]
Confidence = Literal["low", "medium", "high"]
# Provenance of a directional overlay at the assessed moment — historical `T`
# can't always reconstruct one (see plans/native-trade-setup-assessment.md).
OverlayProvenance = Literal["live", "reconstructed", "unavailable"]


class AssessmentFactor(BaseModel):
    """One evidence row. `verdict` is the short headline word (on-side / extended /
    with / reject …); `detail` carries the specifics, distances in points."""

    group: FactorGroup
    key: str = Field(description="Stable factor id, e.g. confluence, dynamic_mean, htf, gaps.")
    label: str
    state: FactorState
    verdict: str
    detail: str


class Lean(BaseModel):
    """The suggested lean from transparent rules over the factor states — an organizer
    of evidence for a human, NOT a predictive score to trade off."""

    verdict: LeanVerdict
    confidence: Confidence
    rationale: str


class InstrumentAssessment(BaseModel):
    ticker: str
    direction: Direction
    spot: Optional[float] = Field(
        None,
        description="Last tick at-or-before the assessed moment; None when unavailable "
        "(e.g. now-mode on local dev, which has no live prices).",
    )
    lean: Lean
    factors: list[AssessmentFactor]


class HistoricalCaveats(BaseModel):
    """Correctness caveats surfaced above the verdict for an `at`-a-moment assessment —
    the state that can't be faithfully reconstructed for a past `T`."""

    fvg_health_no_history: bool = Field(
        True,
        description="zones.health is updated in place, so a historical FVG boundary uses "
        "today's health — never present it with live confidence.",
    )
    rsidir: OverlayProvenance
    trcdir: OverlayProvenance
    trc_reconstruction_note: Optional[str] = None
    contract_note: Optional[str] = Field(
        None, description="Rollover-straddle check result over the HTF window."
    )


class AssessmentReport(BaseModel):
    """The full response: both instruments (MNQ + MES) assessed for the chosen
    direction(s) at one moment. Computed on demand, never stored."""

    generated_at: datetime
    at: Optional[datetime] = Field(None, description="The assessed moment; None = now.")
    is_historical: bool
    caveats: Optional[HistoricalCaveats] = None
    instruments: list[InstrumentAssessment]
