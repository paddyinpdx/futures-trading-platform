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

from constants.levels import all_confluence_sources

GradeLabel = Literal["B", "B+", "A", "A+"]
AlertDirection = Literal["Both", "Long only", "Short only"]

# Old flat sources shape (5 bools) → new per-group source token. Migrated on read.
_LEGACY_SOURCE_FIELDS = {
    "vpl": "VPL",
    "kdl": "KDL",
    "ma": "MA",
    "rvw": "RVW",
    "rvw_dalt": "RVW",
    "two_dvw": "2DVW",
    "2dvw": "2DVW",
}


class LevelSourceConfig(BaseModel):
    """One level-source group: a master enable, per-level opt-outs, and per-level weight
    overrides. A level name absent from `disabled_levels` is enabled; absent from `weights`
    carries weight 1.0 — so newly-registered levels default on at unit weight without a config
    migration. Level names are the registry keys (prior_rth_high, c_poc, rvw_d, 1m200SMA…)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(True, description="Master toggle for the whole source group.")
    disabled_levels: list[str] = Field(
        default_factory=list, description="Registry level names excluded from confluence."
    )
    weights: dict[str, float] = Field(
        default_factory=dict,
        description="Per-level importance overrides (registry name → weight). Absent = 1.0. "
        "A level's confluence contribution is weight × side × slope_factor.",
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
    per_source_vote_cap: float = Field(
        3.0, ge=1, description="Cap on a single source's summed weighted vote (both directions)."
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

    # Every registry source is materialized by _backfill_missing_sources (mode=after), which
    # runs on every construction — so an empty default is filled identically to a pre-seeded one.
    sources: dict[str, LevelSourceConfig] = Field(default_factory=dict)

    grade_bplus: float = Field(3.0, gt=0, description="Weighted total for a B+ grade.")
    grade_a: float = Field(4.0, gt=0, description="Weighted total for an A grade.")
    grade_aplus: float = Field(5.0, gt=0, description="Weighted total for an A+ grade.")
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

    # Slope weighting (applies only to levels that carry a slope — today the natively-computed
    # intraday MAs). A level's slope, relative to the side it votes, multiplies its contribution:
    # converging amplifies (up to slope_max_factor), flat = 1, diverging attenuates toward 0.
    # Defaults are neutral (off) — calibrate slope_scale_pts against the logged live slopes first.
    use_slope_weighting: bool = Field(
        False,
        description="Multiply a level's vote by its slope factor (converging/flat/diverging).",
    )
    slope_deadband_pts: float = Field(
        0.0,
        ge=0,
        description="Aligned slope (pts/bar) below this counts as flat → factor 1.0 (noise guard).",
    )
    slope_scale_pts: float = Field(
        3.0,
        gt=0,
        description="Aligned slope (pts/bar) beyond the deadband that shifts the factor by 1.0. "
        "Smaller = slope bites harder. Calibrate against the '| IMA …(slope±)' heartbeat.",
    )
    slope_max_factor: float = Field(
        2.0, ge=1, description="Ceiling on the converging-slope amplification (floor is 0)."
    )

    @model_validator(mode="before")
    @classmethod
    def _migrate_stored_shape(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        # push_mode moved to the Notifications tab (trade_alerts.conf) — drop it from
        # stored configs so extra="forbid" doesn't 422 (or silently reset to defaults).
        data.pop("push_mode", None)
        # Old flat sources ({"vpl": true, ...}) → per-group ({"VPL": {enabled, disabled_levels}}).
        # Detected by any legacy lowercase field key; the migrated blob is re-saved on next write.
        sources = data.get("sources")
        if isinstance(sources, dict) and any(k in _LEGACY_SOURCE_FIELDS for k in sources):
            migrated: dict[str, dict[str, object]] = {}
            for old_key, enabled in sources.items():
                token = _LEGACY_SOURCE_FIELDS.get(old_key)
                if token is None or not isinstance(enabled, bool):
                    continue
                migrated.setdefault(token, {"enabled": enabled, "disabled_levels": []})
            data["sources"] = migrated
        return data

    @model_validator(mode="after")
    def _backfill_missing_sources(self) -> "ConfluenceConfig":
        # Any known source absent from a stored blob defaults to enabled — so a newly-added
        # source (e.g. the computed IMA group) is on for pre-existing configs without a
        # migration, and "absent" never silently means "disabled."
        for src in all_confluence_sources():
            self.sources.setdefault(src, LevelSourceConfig())
        return self


def default_confluence_config() -> ConfluenceConfig:
    return ConfluenceConfig()
