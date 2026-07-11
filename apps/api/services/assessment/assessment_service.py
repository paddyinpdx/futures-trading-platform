"""Assessment orchestration: gather both instruments ≤T, score, assemble the report.

Reuses score_confluence verbatim (the live detector's arithmetic) — the assessment is
orchestration, not new market math. Advisory-only: the returned report is never consumed
by the engine. Design: plans/native-trade-setup-assessment.md.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Optional, cast

import asyncpg

from repositories.system_settings import SystemSettingsRepository
from schemas.assessment import (
    AssessmentReport,
    Direction,
    HistoricalCaveats,
    InstrumentAssessment,
    Lean,
)
from services.assessment._factors import (
    DYNAMIC_MEAN_SOURCES,
    _SourceVote,
    factor_alerts,
    factor_approach,
    factor_confluence,
    factor_dynamic_mean,
    factor_gaps,
    factor_overlays,
    factor_session,
    side_of,
)
from services.assessment._gather import InstrumentFacts, gather_instrument
from services.assessment._lean import compute_lean
from services.confluence_settings import load_confluence_config
from subscribers.confluence_detector_subscriber import _approach_met, ScoredLevel, score_confluence
from utils.time import now_pt

_INSTRUMENTS = ("MNQ", "MES")


class AssessmentService:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def assess(
        self,
        mnq_direction: Direction,
        mes_direction: Direction,
        at: Optional[datetime] = None,
        excluded: frozenset[str] = frozenset(),
        required: frozenset[str] = frozenset(),
    ) -> AssessmentReport:
        is_now = at is None
        at_eff = at or now_pt()
        cfg = await load_confluence_config(SystemSettingsRepository(self.pool))
        dirs = {"MNQ": mnq_direction, "MES": mes_direction}

        gathered = await asyncio.gather(
            *(gather_instrument(self.pool, tk, at_eff, is_now, cfg) for tk in _INSTRUMENTS)
        )
        facts = dict(zip(_INSTRUMENTS, gathered, strict=True))
        instruments = [
            self._assess_one(facts[tk], dirs[tk], excluded, required) for tk in _INSTRUMENTS
        ]
        caveats = None if is_now else self._caveats(list(facts.values()))
        return AssessmentReport(
            generated_at=now_pt(),
            at=at,
            is_historical=not is_now,
            caveats=caveats,
            instruments=instruments,
        )

    def _assess_one(
        self,
        facts: InstrumentFacts,
        direction: Direction,
        excluded: frozenset[str] = frozenset(),
        required: frozenset[str] = frozenset(),
    ) -> InstrumentAssessment:
        if facts.spot is None or facts.cfg is None:
            factors = [
                factor_session(facts.minute_of_day_pt, facts.rth_open, facts.rth_close),
                factor_alerts(direction, facts.alert_hits),
                factor_overlays(
                    direction, facts.rsi_dir, facts.trc_dir, facts.rsi_prov, facts.trc_prov
                ),
            ]
            lean = Lean(
                verdict="WAIT-FOR",
                confidence="low",
                rationale="No price for this moment (local dev has no live prices) — pick a "
                "historical moment with data.",
            )
            return InstrumentAssessment(
                ticker=facts.ticker, direction=direction, spot=None, lean=lean, factors=factors
            )

        side = side_of(direction)
        score = score_confluence(
            facts.spot, facts.scored_levels, facts.cfg, facts.rsi_dir, facts.trc_dir
        )
        contributing = [
            _SourceVote(str(c["source"]), float(cast(float, c["vote"]))) for c in score.contributing
        ]
        n_structural = sum(
            1 for lvl in facts.scored_levels if self._structural_on_side(lvl, facts.spot, side)
        )
        approached = _approach_met(
            facts.swing_hi, facts.swing_lo, facts.spot, side, facts.approach_threshold
        )
        factors = [
            factor_confluence(direction, contributing, score.grade, n_structural),
            factor_dynamic_mean(direction, contributing, facts.ima_notes, facts.vwap_note),
            factor_gaps(direction, facts.spot, facts.gaps),
            factor_approach(
                direction,
                facts.spot,
                facts.nearest_support,
                facts.nearest_resistance,
                approached,
                facts.near_band,
            ),
            factor_session(facts.minute_of_day_pt, facts.rth_open, facts.rth_close),
            factor_alerts(direction, facts.alert_hits),
            factor_overlays(
                direction, facts.rsi_dir, facts.trc_dir, facts.rsi_prov, facts.trc_prov
            ),
        ]
        # Every factor still ships (the UI renders the toggle rows); the lean is computed from
        # only the enabled ones — compute_lean tolerates a missing factor by design.
        lean = compute_lean(direction, [f for f in factors if f.key not in excluded], required)
        return InstrumentAssessment(
            ticker=facts.ticker, direction=direction, spot=facts.spot, lean=lean, factors=factors
        )

    @staticmethod
    def _structural_on_side(lvl: ScoredLevel, spot: float, side: int) -> bool:
        side_l = 1 if lvl.price < spot else -1
        return side_l == side and lvl.source not in DYNAMIC_MEAN_SOURCES

    @staticmethod
    def _caveats(facts_list: list[InstrumentFacts]) -> HistoricalCaveats:
        trc_prov = (
            "reconstructed"
            if any(f.trc_prov == "reconstructed" for f in facts_list)
            else "unavailable"
        )
        notes = [f.trc_note for f in facts_list if f.trc_note]
        return HistoricalCaveats(
            fvg_health_no_history=True,
            rsidir="unavailable",
            trcdir=trc_prov,
            trc_reconstruction_note="; ".join(dict.fromkeys(notes)) or None,
            contract_note=None,
        )
