"""Trade-setup assessment endpoint — compute-and-return, never stored.

GET /assess?mnq_direction=&mes_direction=&at= → both instruments assessed for the chosen
direction(s) at one moment (now, or a historical PT moment). Advisory-only. Design:
plans/native-trade-setup-assessment.md.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import asyncpg
from fastapi import APIRouter, Depends, Query

from constants.market import PT_TZ
from schemas.assessment import AssessmentReport, Direction
from services.assessment import AssessmentService
from utils.dependencies import get_db

router = APIRouter(prefix="/assess", tags=["Assessment"])


def _localize_pt(at: Optional[datetime]) -> Optional[datetime]:
    """A naive `at` is interpreted as Pacific (the operator picks a PT wall-clock moment);
    an offset-aware `at` is respected as given."""
    if at is None or at.tzinfo is not None:
        return at
    return PT_TZ.localize(at)


@router.get("", response_model=AssessmentReport)
async def assess(
    mnq_direction: Direction = Query(description="Proposed MNQ direction."),
    mes_direction: Direction = Query(description="Proposed MES direction."),
    at: Optional[datetime] = Query(
        None, description="Historical moment (PT wall-clock). Omit to assess now."
    ),
    exclude: Optional[list[str]] = Query(
        None, description="Factor keys to omit from the lean (rows still returned for display)."
    ),
    require: Optional[list[str]] = Query(
        None, description="Factor keys that must be positive for a TAKE (else capped at WAIT-FOR)."
    ),
    pool: asyncpg.Pool = Depends(get_db),
) -> AssessmentReport:
    return await AssessmentService(pool).assess(
        mnq_direction,
        mes_direction,
        _localize_pt(at),
        frozenset(exclude or []),
        frozenset(require or []),
    )
