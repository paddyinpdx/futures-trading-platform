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
    """One level-source group: per-level weight overrides only (registry name → weight). A level
    absent from `weights` carries its registry default (LEVEL_DEFAULT_WEIGHTS, else 1.0) — so a
    newly-registered level participates without a config migration. **Weight 0 casts the level
    out (no vote)** — there is no separate enable flag; the weight IS the on/off. Level names are
    the registry keys (prior_rth_high, c_poc, rvw_d_u1, supply, 1m200SMA…)."""

    model_config = ConfigDict(extra="forbid")

    weights: dict[str, float] = Field(
        default_factory=dict,
        description="Per-level importance overrides (registry name → weight). Absent = registry "
        "default. 0 = disabled. Contribution is weight × side × slope_factor.",
    )


class ConfluenceConfig(BaseModel):
    """Full configuration for the native confluence detector (advisory only)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    ticker: str = Field(
        "both", description="Ticker(s) to evaluate confluence on: MES, MNQ, or both."
    )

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
    min_grade: GradeLabel = Field("A", description="Only alert at this grade or better.")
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
    approach_pts: float = Field(
        100.0,
        ge=0,
        description="Require an approach INTO the confluence before alerting: price must have "
        "swung this far (MNQ pts, auto-scaled ×0.4 on ES/MES) into the level — fallen this far "
        "from the swing high for a long (support), risen this far from the swing low for a short "
        "(resistance). Filters churn/drift-in setups where price never really approached. Swing "
        "extremes reset on a same-size reversal and at each RTH/ON boundary. 0 = no approach gate.",
    )

    use_rsi_overlay: bool = Field(True, description="Fold the RSIDIR ±1 directional vote in.")
    use_trc_overlay: bool = Field(True, description="Fold the TRCDIR counter-regime −1 penalty in.")
    overlay_stale_min: float = Field(
        10.0,
        gt=0,
        description="Treat an RSIDIR/TRCDIR read older than this (min) as neutral.",
    )

    # Slope weighting is ALWAYS ON (no toggle) and applies to levels that carry a slope — the
    # natively-computed intraday MAs (and the RVW levels once their slope tracker lands). A level's
    # slope, RELATIVE to the side it votes, is a signed multiplier: aligned (with the vote)
    # reinforces up to 2×, flat = 1×, against attenuates toward 0 (a steep opposing slope negates
    # the vote). Calibrate slope_scale_pts against the logged live slopes.
    slope_deadband_pts: float = Field(
        0.0,
        ge=0,
        description="Aligned slope (pts/bar) below this counts as flat → factor 1.0 (noise guard).",
    )
    slope_scale_pts: float = Field(
        3.0,
        gt=0,
        description="Aligned slope (pts/bar) beyond the deadband that shifts the factor by 1.0 "
        "(clamped to ±1 → factor 0…2). Smaller = slope bites harder. Calibrate against the "
        "'| IMA …(slope±)' heartbeat.",
    )

    # RVW slope has its own knobs: unlike the per-bar MA slope, it is the VWAP's change over a
    # minutes-lookback (Keryx computes it from the append-only rvw_* level history — the indicator
    # never sends it). Defaults are pegged to rolling-vwap.pine's on-chart 🟢/🔴/🟡 dot so the
    # confluence slope-weight and the dot the operator watches agree: 15 min ≈ its 3-bar 5m lookback,
    # and the 1.0-pt MNQ deadband ≈ its neutral threshold. deadband/scale are MNQ pts, auto-scaled
    # ×0.4 on ES/MES in the detector (like approach_pts). σ bands inherit their centerline's slope.
    rvw_slope_lookback_min: float = Field(
        15.0,
        gt=0,
        description="Window (minutes) over which the RVW centerline's slope is measured "
        "(value now − value this many minutes ago). ≈ the on-chart VWAP slope dot's 3-bar 5m lookback.",
    )
    rvw_slope_deadband_pts: float = Field(
        1.0,
        ge=0,
        description="RVW slope (MNQ pts over the lookback, ×0.4 on ES/MES) below this counts as flat "
        "→ factor 1.0. ≈ rolling-vwap.pine's neutral dot threshold.",
    )
    rvw_slope_scale_pts: float = Field(
        8.0,
        gt=0,
        description="Aligned RVW slope (MNQ pts over the lookback, ×0.4 on ES/MES) beyond the "
        "deadband that shifts the factor by 1.0 (clamped ±1 → 0…2). Smaller = slope bites harder. "
        "Calibrate against the '| RVW …(slope±)' heartbeat.",
    )

    @model_validator(mode="before")
    @classmethod
    def _migrate_stored_shape(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        # push_mode moved to the Notifications tab (trade_alerts.conf) — drop it from
        # stored configs so extra="forbid" doesn't 422 (or silently reset to defaults).
        data.pop("push_mode", None)
        # The master enable was removed — the confluence engine is always on. Drop a
        # stored `enabled` so old blobs don't 422 under extra="forbid".
        data.pop("enabled", None)
        # slope_max_factor retired (the signed slope factor is fixed to ±1 → 0…2) and slope
        # weighting is now always-on (no use_slope_weighting toggle). Strip both.
        data.pop("slope_max_factor", None)
        data.pop("use_slope_weighting", None)
        # Old flat sources ({"vpl": true, ...}) → per-group ({"VPL": {weights: {}}}).
        # Detected by any legacy lowercase field key; the migrated blob is re-saved on next write.
        sources = data.get("sources")
        if isinstance(sources, dict) and any(k in _LEGACY_SOURCE_FIELDS for k in sources):
            migrated: dict[str, dict[str, object]] = {}
            for old_key, enabled in sources.items():
                token = _LEGACY_SOURCE_FIELDS.get(old_key)
                if token is None or not isinstance(enabled, bool):
                    continue
                migrated.setdefault(token, {"weights": {}})
            data["sources"] = migrated
        elif isinstance(sources, dict):
            for grp in sources.values():
                if not isinstance(grp, dict):
                    continue
                # The removed per-group enable — strip so old blobs don't 422 under extra="forbid".
                grp.pop("enabled", None)
                # `disabled_levels` retired: a disabled level is now weight 0. Fold any stored
                # names into the weights map (without clobbering an explicit weight already set).
                disabled = grp.pop("disabled_levels", None)
                if isinstance(disabled, list) and disabled:
                    weights = grp.setdefault("weights", {})
                    if isinstance(weights, dict):
                        for name in disabled:
                            if isinstance(name, str):
                                weights.setdefault(name, 0.0)
        return data

    @model_validator(mode="after")
    def _backfill_missing_sources(self) -> "ConfluenceConfig":
        # Any known source absent from a stored blob defaults to active (all its levels on) —
        # so a newly-added source (e.g. the computed IMA group) participates for pre-existing
        # configs without a migration, and "absent" never silently means "disabled."
        for src in all_confluence_sources():
            self.sources.setdefault(src, LevelSourceConfig())
        return self


def default_confluence_config() -> ConfluenceConfig:
    return ConfluenceConfig()
