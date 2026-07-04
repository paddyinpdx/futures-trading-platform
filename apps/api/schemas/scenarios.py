"""
Pydantic models for the native **scenario** detectors' configuration.

Stored as a single JSONB blob under the ``scenarios_config`` key in system_settings
(validated on write, json.loads + validated on read). Each scenario is an advisory-only
setup detector: it emits a native alert when its multi-stage pattern completes but never
qualifies or opens a trade. Operator-tweakable from Native Alerts → Scenarios.

First scenario: **Prior-RTH Failed Breakout** (bull-trap / bear-trap reversal). It is the
live port of scripts/analysis/prev_rth_high_low_reclaim_failure.py — most fields mirror that
script's flags, but live drops the post-split stay-out (hold-end / extreme-invalidation) and
adds a cooldown, and the split default is widened (09:00 vs the script's 08:00).
See plans/native-alerts-feed-and-scenarios.md.
"""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

ScenarioTicker = Literal["MES", "MNQ", "both"]
ScenarioLevel = Literal["high", "low", "both"]
TakeoutMode = Literal["wick", "close"]


def _validate_hhmm(v: str) -> str:
    if not _HHMM.match(v):
        raise ValueError(f"time must be HH:MM (00:00–23:59), got {v!r}")
    return v


class PriorRthFailedBreakoutConfig(BaseModel):
    """Prior-RTH failed-breakout reversal detector (advisory only).

    Price sweeps or temporarily holds beyond the prior RTH session's high/low (often on a
    pre-market data-release run-up) but fails to ultimately reclaim it, then loses it back
    before the split time — a bull-trap (short the failed high) / bear-trap (long the
    failed low). The advisory fires at the **reclaim**, the actionable reversal moment.

    The detector is always on. Nothing is UI-exposed — every field is a backtest-decided
    constant, edited via PUT /settings/scenarios only if a re-validation calls for it.
    `ticker` and `rth_level` are fixed at `both` (the operator has no reason to narrow them).
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    # --- Backtest-decided constants (not UI-exposed) ---
    ticker: ScenarioTicker = Field("both", description="Watch MES, MNQ, or both (fixed at both).")
    rth_level: ScenarioLevel = Field(
        "both", description="Watch the prior RTH high, low, or both (fixed at both)."
    )
    takeout_mode: TakeoutMode = Field(
        "wick",
        description="'wick' = a 5m bar pokes beyond the level — the superset that catches both "
        "a pure sweep and a close-beyond-then-reclaim; 'close' = a 5m close beyond only.",
    )
    min_move_mes_pts: float = Field(
        25.0, gt=0, description="Min run-in (MES pts) into the take-out from the run-start extreme."
    )
    min_move_mnq_pts: float = Field(
        100.0,
        gt=0,
        description="Min run-in (MNQ pts) into the take-out from the run-start extreme.",
    )
    run_start_pt: str = Field(
        "05:30",
        description="PT time the run-in is measured from — 05:30 counts a pre-market leg.",
    )
    min_hold_bars: int = Field(
        1,
        ge=1,
        description="Min 5m bars held beyond the level to count as accepted (1 = a single sweep).",
    )
    split_pt: str = Field(
        "09:00",
        description="PT deadline — the take-out → hold → reclaim must complete before this. "
        "Widened from 08:00 to 09:00 to catch late-forming morning traps.",
    )
    break_buffer_pts: float = Field(
        0.0, ge=0, description="Hysteresis pts a close/wick must clear to count as beyond/lost."
    )
    cooldown_min: int = Field(
        30, ge=0, description="Minutes to suppress a repeat fire on the same ticker+level."
    )

    @model_validator(mode="before")
    @classmethod
    def _drop_removed(cls, data: object) -> object:
        # The master enable was removed — the detector is always on. Drop a stored
        # `enabled` so old blobs don't 422 under extra="forbid".
        if isinstance(data, dict):
            data.pop("enabled", None)
        return data

    @field_validator("run_start_pt", "split_pt")
    @classmethod
    def _check_time(cls, v: str) -> str:
        return _validate_hhmm(v)


class ScenariosConfig(BaseModel):
    """All native scenario detectors. One typed field per scenario (add a field per new one)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    prior_rth_failed_breakout: PriorRthFailedBreakoutConfig = Field(
        default_factory=PriorRthFailedBreakoutConfig
    )


def default_scenarios_config() -> ScenariosConfig:
    return ScenariosConfig()
