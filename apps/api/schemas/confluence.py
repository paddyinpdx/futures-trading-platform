"""
Pydantic model for the native confluence engine's configuration.

Stored as a single JSONB blob under the ``confluence_config`` key in the
system_settings table (validated on write, json.loads + validated on read). Every
field is operator-tweakable from the dedicated Confluence settings page — nothing
here is hard-coded in the engine. Defaults are ported from the retired
confluence-detector.pine. See plans/native-confluence-detector.md.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

GradeLabel = Literal["B", "B+", "A", "A+"]
AlertDirection = Literal["Both", "Long only", "Short only"]


class ConfluenceSources(BaseModel):
    """Which level sources feed the engine. Each must be emitting webhooks."""

    model_config = ConfigDict(extra="forbid")

    vpl: bool = Field(True, description="VP-HD volume-profile levels (POC/VAH/VAL).")
    kdl: bool = Field(True, description="Key Daily Levels (PDH/PDL, settlement, IB).")
    ma: bool = Field(True, description="Moving Averages (dynamic — re-emit each bar).")
    rvw: bool = Field(True, description="Rolling VWAP anchors + σ bands (dynamic).")
    two_dvw: bool = Field(
        True, alias="2dvw", description="2-Day VWAP (dynamic — re-emit each bar)."
    )


class ConfluenceConfig(BaseModel):
    """Full configuration for the native confluence detector (advisory only)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    enabled: bool = Field(False, description="Master switch for the confluence engine.")
    ticker: str = Field("MNQ", description="Ticker to evaluate confluence on (e.g. MNQ, MES).")

    proximity_pts: float = Field(
        15.0,
        gt=0,
        description="How close (MNQ pts) a level must be to price to count. Auto-scaled "
        "×0.4 on ES/MES roots.",
    )
    per_source_vote_cap: int = Field(
        3, ge=1, le=5, description="Cap on a single source's level count (vote)."
    )
    dynamic_level_max_age_min: float = Field(
        10.0,
        gt=0,
        description="Drop MA/RVW/2DVW levels older than this (min) — a dead dynamic feed "
        "votes nothing rather than a frozen ghost. Static sources (KDL/VPL) exempt.",
    )
    vwap_overlap_cluster_pts: float = Field(
        5.0,
        ge=0,
        description="Collapse RVW anchor levels within this many MNQ pts (auto-scaled ×0.4 "
        "on ES/MES) into a single vote — absorbs post-reset overlaps (weekly≈daily on the "
        "first day of the week, etc.). Each VWAP anchor already contributes at most one level "
        "(the one nearest price). 0 = no cross-anchor collapse.",
    )

    sources: ConfluenceSources = Field(default_factory=ConfluenceSources)

    grade_bplus: int = Field(3, ge=1, description="Net confluence total for a B+ grade.")
    grade_a: int = Field(4, ge=1, description="Net confluence total for an A grade.")
    grade_aplus: int = Field(5, ge=1, description="Net confluence total for an A+ grade.")
    min_grade: GradeLabel = Field("B+", description="Only alert at this grade or better.")
    alert_dir: AlertDirection = Field("Both", description="Which directional setups to alert on.")
    require_vwap_for_grade: bool = Field(
        True,
        description="Require a VWAP (RVW) level on the setup side before a setup can grade or "
        "alert — no VWAP confluence, no grade.",
    )

    cooldown_pts: float = Field(
        50.0,
        ge=0,
        description="Price must travel this far (MNQ pts) before re-alerting. Auto-scaled "
        "×0.4 on ES/MES. 0 = no points cooldown.",
    )

    use_rsi_overlay: bool = Field(True, description="Fold the RSIDIR ±1 directional vote in.")
    use_trc_overlay: bool = Field(True, description="Fold the TRCDIR counter-regime −1 penalty in.")
    overlay_stale_min: float = Field(
        10.0,
        gt=0,
        description="Treat an RSIDIR/TRCDIR read older than this (min) as neutral.",
    )

    @model_validator(mode="before")
    @classmethod
    def _strip_removed_keys(cls, data: object) -> object:
        # push_mode moved to the Notifications tab (trade_alerts.conf) — drop it from
        # stored configs so extra="forbid" doesn't 422 (or silently reset to defaults).
        if isinstance(data, dict):
            data.pop("push_mode", None)
        return data


def default_confluence_config() -> ConfluenceConfig:
    return ConfluenceConfig()
