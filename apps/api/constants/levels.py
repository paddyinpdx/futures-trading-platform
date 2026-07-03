"""
Centralized Level Registry — single source of truth for structural levels.

Both data_availability.py and _level_tiers.py import from here.
If a level appears in a tier but not in a registered source or computed set,
import raises RuntimeError.
"""

from dataclasses import dataclass
from datetime import date

# Source -> expected levels (for data availability checking via DB)
# Only includes levels that come from TradingView alerts and are stored in DB.
# Computed levels (D8EMA, intraday MAs) are in COMPUTED_LEVELS_BY_SOURCE.
LEVEL_SOURCES: dict[str, list[str]] = {
    "KDL": [
        "prior_rth_high",
        "prior_rth_low",
        "settlement",
        "on_high",
        "on_low",
        "prior_halfback",
    ],
    "VPL": ["c_poc", "c_vah", "c_val"],
    "RVW": ["rvw_d", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
    "MA": ["D5SMA", "D8EMA", "D21EMA", "D50SMA", "D200SMA"],
    "2DVW": ["2dvw"],
}

# Human-facing labels for the confluence level-catalog UI (Native Alerts → Confluences).
# Single source of truth for the group + per-level names shown as collapsible checkboxes.
SOURCE_GROUP_LABELS: dict[str, str] = {
    "KDL": "Key Daily Levels",
    "VPL": "VP-HD (POC/VAH/VAL)",
    "MA": "Moving Averages",
    "RVW": "Rolling VWAP",
    "2DVW": "2-Day VWAP",
}

LEVEL_DISPLAY_LABELS: dict[str, str] = {
    "prior_rth_high": "Prior RTH High",
    "prior_rth_low": "Prior RTH Low",
    "settlement": "Settlement",
    "on_high": "Overnight High",
    "on_low": "Overnight Low",
    "prior_halfback": "Prior Halfback",
    "c_poc": "POC",
    "c_vah": "VAH",
    "c_val": "VAL",
    "rvw_d": "Daily VWAP",
    "rvw_w": "Weekly VWAP",
    "rvw_m": "Monthly VWAP",
    "rvw_q": "Quarterly VWAP",
    "rvw_y": "Yearly VWAP",
    "D5SMA": "Daily 5 SMA",
    "D8EMA": "Daily 8 EMA",
    "D21EMA": "Daily 21 EMA",
    "D50SMA": "Daily 50 SMA",
    "D200SMA": "Daily 200 SMA",
    "2dvw": "2-Day VWAP",
}


@dataclass(frozen=True)
class ComputedMaSpec:
    """An intraday MA the confluence detector computes ITSELF from the price stream
    (never TradingView-sourced, never written to the `levels` table). `bucket_min` is the
    candle interval, `ma_type` is SMA|EMA."""

    name: str
    source: str
    bucket_min: int
    period: int
    ma_type: str
    display: str


# The ONLY intraday MAs surfaced to confluence. Operator scope (2026-07): just these two
# "matter for key setups." Kept OUT of LEVEL_SOURCES so data-availability/staleness (which
# expects DB rows) never flags them; the confluence catalog + config include them via
# all_confluence_sources(). Slope is computed natively alongside — no Pine emit, no DB column.
CONFLUENCE_COMPUTED_MAS: tuple[ComputedMaSpec, ...] = (
    ComputedMaSpec("1m200SMA", "IMA", 1, 200, "SMA", "1m 200 SMA"),
    ComputedMaSpec("5m21EMA", "IMA", 5, 21, "EMA", "5m 21 EMA"),
)

CONFLUENCE_COMPUTED_SOURCES: dict[str, list[str]] = {}
for _spec in CONFLUENCE_COMPUTED_MAS:
    CONFLUENCE_COMPUTED_SOURCES.setdefault(_spec.source, []).append(_spec.name)
    LEVEL_DISPLAY_LABELS[_spec.name] = _spec.display
SOURCE_GROUP_LABELS["IMA"] = "Intraday MA"


def all_confluence_sources() -> dict[str, list[str]]:
    """Full confluence source→level catalog: TradingView-sourced (LEVEL_SOURCES) plus the
    natively-computed intraday MAs (CONFLUENCE_COMPUTED_SOURCES). Drives the levels-catalog
    endpoint and the ConfluenceConfig default/backfill of source groups."""
    return {**LEVEL_SOURCES, **CONFLUENCE_COMPUTED_SOURCES}


# Computed levels — auto-calculated from price data, never stored in DB.
# Keyed by source for UI display (e.g., "MA: auto-calculated").
# Note: All daily MAs and VWAPs moved to LEVEL_SOURCES (DB-sourced from TradingView).
COMPUTED_LEVELS_BY_SOURCE: dict[str, list[str]] = {}

# Computed intraday MAs — derived from price data, never stored in DB.
COMPUTED_MA_LEVELS: frozenset[str] = frozenset({"5m8EMA", "5m21EMA"})

# All daily MAs are now DB-sourced from TradingView. No seeds needed.
DAILY_EMA_SEEDS: dict[str, list[tuple[date, float]]] = {}

# Source classification for overall severity
PRIMARY_SOURCES: frozenset[str] = frozenset({"KDL", "VPL"})
SECONDARY_SOURCES: frozenset[str] = frozenset({"RVW", "2DVW"})


@dataclass(frozen=True)
class SourceCadence:
    """Expected reporting cadence for a level source — drives BOTH the live Levels-Data
    staleness flag (`stale_after_min`) and the cadence label shown in the health tooltip
    (`label`, mirroring the Indicator Heartbeats "5m TF" style)."""

    stale_after_min: float
    label: str


# Expected emit cadence per level source, from observed prod cadence (2026-07):
#   VPL / RVW / 2DVW stream every ~5m bar (RVW's M/Q/Y re-emit every bar too, not daily);
#   MA re-emits on the 4h boundary (moving-averages.pine `timeframe.change('240')`);
#   KDL prior-day / session levels arrive once daily (~15:05 PT, on_high/on_low ~06:35 PT).
# `stale_after_min` = cadence + grace (a couple missed 5m bars; ~1h over MA's 4h to clear
# the maintenance halt; KDL tolerates a full weekend so Fri→Mon prior-day levels don't
# false-flag). Staleness is only evaluated when the feed is expected to be streaming
# (see _level_feed_expected in data_availability.py).
SOURCE_CADENCE: dict[str, SourceCadence] = {
    "KDL": SourceCadence(66 * 60, "daily"),
    "VPL": SourceCadence(15, "5m"),
    "RVW": SourceCadence(15, "5m"),
    "MA": SourceCadence(5 * 60, "4h"),
    "2DVW": SourceCadence(15, "5m"),
}

# Overnight-session levels — require a preceding overnight session.
# Sunday Globex open has no overnight (market closed Saturday), so these
# levels won't exist for Sunday dates.
OVERNIGHT_LEVELS: frozenset[str] = frozenset({"on_high", "on_low"})

# Prior-day levels — stored on day N but relevant for trading on day N+1.
# Includes RTH structural levels (KDL), daily MAs (MA), and longer-period VWAPs
# (M/Q/Y). VPL is excluded: its composite/session profiles now re-emit every 5m
# (fresh intraday), so they no longer carry day-shift freshness semantics.
# Single source of truth for which levels have day-shift freshness semantics.
PRIOR_DAY_LEVELS: frozenset[str] = frozenset(
    {
        "prior_rth_high",
        "prior_rth_low",
        "settlement",
        "prior_halfback",
        "D5SMA",
        "D8EMA",
        "D21EMA",
        "D50SMA",
        "D200SMA",
        "rvw_m",
        "rvw_q",
        "rvw_y",
    }
)
