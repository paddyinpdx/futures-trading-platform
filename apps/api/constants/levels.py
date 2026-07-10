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
    "VPL": [
        "c_poc",
        "c_vah",
        "c_val",
        "c_lvn1",
        "s_poc",
        "s_vah",
        "s_val",
        "p_poc",
        "p_vah",
        "p_val",
    ],
    "RVW": [
        "rvw_d",
        "rvw_d_u1",
        "rvw_d_l1",
        "rvw_w",
        "rvw_w_u1",
        "rvw_w_l1",
        "rvw_m",
        "rvw_m_u1",
        "rvw_m_l1",
        "rvw_q",
        "rvw_q_u1",
        "rvw_q_l1",
        "rvw_y",
        "rvw_y_u1",
        "rvw_y_l1",
    ],
    "MA": ["D5SMA", "D8EMA", "D21EMA", "D50SMA", "D200SMA"],
    "2DVW": ["2dvw"],
}

# Human-facing labels for the confluence level-catalog UI (Native Alerts → Confluences).
# Single source of truth for the group + per-level names shown as collapsible checkboxes.
SOURCE_GROUP_LABELS: dict[str, str] = {
    "KDL": "Key Daily Levels",
    "VPL": "Volume Profile",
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
    "c_poc": "Composite POC",
    "c_vah": "Composite VAH",
    "c_val": "Composite VAL",
    "c_lvn1": "Composite LVN",
    "s_poc": "Session POC",
    "s_vah": "Session VAH",
    "s_val": "Session VAL",
    "p_poc": "Prior RTH POC",
    "p_vah": "Prior RTH VAH",
    "p_val": "Prior RTH VAL",
    "rvw_d": "Daily VWAP",
    "rvw_d_u1": "Daily VWAP +1σ",
    "rvw_d_l1": "Daily VWAP -1σ",
    "rvw_w": "Weekly VWAP",
    "rvw_w_u1": "Weekly VWAP +1σ",
    "rvw_w_l1": "Weekly VWAP -1σ",
    "rvw_m": "Monthly VWAP",
    "rvw_m_u1": "Monthly VWAP +1σ",
    "rvw_m_l1": "Monthly VWAP -1σ",
    "rvw_q": "Quarterly VWAP",
    "rvw_q_u1": "Quarterly VWAP +1σ",
    "rvw_q_l1": "Quarterly VWAP -1σ",
    "rvw_y": "Yearly VWAP",
    "rvw_y_u1": "Yearly VWAP +1σ",
    "rvw_y_l1": "Yearly VWAP -1σ",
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
    ComputedMaSpec("5m8EMA", "IMA", 5, 8, "EMA", "5m 8 EMA"),
    ComputedMaSpec("5m21EMA", "IMA", 5, 21, "EMA", "5m 21 EMA"),
)

CONFLUENCE_COMPUTED_SOURCES: dict[str, list[str]] = {}
for _spec in CONFLUENCE_COMPUTED_MAS:
    CONFLUENCE_COMPUTED_SOURCES.setdefault(_spec.source, []).append(_spec.name)
    LEVEL_DISPLAY_LABELS[_spec.name] = _spec.display
SOURCE_GROUP_LABELS["IMA"] = "Intraday MA"

# FVG — a computed confluence source: the detector reads the nearest active FVG zone on the
# approach side from the `zones` table and feeds its dynamic boundary as a level. Never a DB
# level row, never data-availability-tracked. Two "levels": supply (resistance) / demand (support).
CONFLUENCE_COMPUTED_SOURCES["FVG"] = ["supply", "demand"]
SOURCE_GROUP_LABELS["FVG"] = "FVG"
LEVEL_DISPLAY_LABELS["supply"] = "Supply Zone"
LEVEL_DISPLAY_LABELS["demand"] = "Demand Zone"

# Per-level default base weight for confluence scoring (relative importance). Absent = 1.0;
# operator overrides live in ConfluenceConfig.sources[src].weights. Weight 0 = level cast out
# (no vote) — there is no separate enable flag. Liquidity levels (FVG, volume-profile nodes)
# outweigh behavioral (prior highs/lows); σ bands are secondary; intraday MAs lead (slope talks).
LEVEL_DEFAULT_WEIGHTS: dict[str, float] = {
    "prior_rth_high": 1.5,
    "prior_rth_low": 1.5,
    "settlement": 1.0,
    "on_high": 1.0,
    "on_low": 1.0,
    "prior_halfback": 0.75,
    "c_poc": 1.5,
    "c_vah": 1.5,
    "c_val": 1.5,
    "c_lvn1": 1.25,
    "s_poc": 1.25,
    "s_vah": 1.0,
    "s_val": 1.0,
    "p_poc": 1.25,
    "p_vah": 1.0,
    "p_val": 1.0,
    "supply": 1.5,
    "demand": 1.5,
    "D5SMA": 1.0,
    "D8EMA": 1.0,
    "D21EMA": 1.0,
    "D50SMA": 1.0,
    "D200SMA": 1.0,
    "1m200SMA": 1.5,
    "5m8EMA": 1.0,
    "5m21EMA": 1.25,
    "rvw_d": 1.0,
    "rvw_w": 1.0,
    "rvw_m": 1.25,
    "rvw_q": 1.25,
    "rvw_y": 1.25,
    "2dvw": 1.0,
    "rvw_d_u1": 0.5,
    "rvw_d_l1": 0.5,
    "rvw_w_u1": 0.5,
    "rvw_w_l1": 0.5,
    "rvw_m_u1": 0.5,
    "rvw_m_l1": 0.5,
    "rvw_q_u1": 0.5,
    "rvw_q_l1": 0.5,
    "rvw_y_u1": 0.5,
    "rvw_y_l1": 0.5,
}

# Ordered display grouping for the Confluences tab. Decouples the UI heading from the alert
# source code: a group may mix sources (VWAP = RVW + 2DVW; Moving Averages = IMA + MA). Each
# catalog level carries its own (source, name); the config + detector stay keyed by source.
CONFLUENCE_LEVEL_GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Key Daily Levels", [("KDL", _n) for _n in LEVEL_SOURCES["KDL"]]),
    (
        "Moving Averages",
        [("IMA", "1m200SMA"), ("IMA", "5m8EMA"), ("IMA", "5m21EMA")]
        + [("MA", _n) for _n in LEVEL_SOURCES["MA"]],
    ),
    ("Volume Profile", [("VPL", _n) for _n in LEVEL_SOURCES["VPL"]]),
    (
        "VWAP",
        [
            ("RVW", "rvw_d"),
            ("RVW", "rvw_d_u1"),
            ("RVW", "rvw_d_l1"),
            ("2DVW", "2dvw"),
            ("RVW", "rvw_w"),
            ("RVW", "rvw_w_u1"),
            ("RVW", "rvw_w_l1"),
            ("RVW", "rvw_m"),
            ("RVW", "rvw_m_u1"),
            ("RVW", "rvw_m_l1"),
            ("RVW", "rvw_q"),
            ("RVW", "rvw_q_u1"),
            ("RVW", "rvw_q_l1"),
            ("RVW", "rvw_y"),
            ("RVW", "rvw_y_u1"),
            ("RVW", "rvw_y_l1"),
        ],
    ),
    ("FVG", [("FVG", "supply"), ("FVG", "demand")]),
]


def all_confluence_sources() -> dict[str, list[str]]:
    """Full confluence source→level catalog: TradingView-sourced (LEVEL_SOURCES) plus the
    natively-computed sources (CONFLUENCE_COMPUTED_SOURCES: intraday MAs + FVG). Drives the
    ConfluenceConfig default/backfill of source groups; the levels-catalog endpoint groups
    these into the display sections of CONFLUENCE_LEVEL_GROUPS."""
    return {**LEVEL_SOURCES, **CONFLUENCE_COMPUTED_SOURCES}


# Every (source, name) in a display group must be a real catalog level with a label — guard
# against a typo silently dropping a checkbox from the UI.
_catalog = all_confluence_sources()
for _group, _levels in CONFLUENCE_LEVEL_GROUPS:
    for _src, _name in _levels:
        if _name not in _catalog.get(_src, []):
            raise RuntimeError(f"CONFLUENCE_LEVEL_GROUPS: {_src}/{_name} not in catalog")
        if _name not in LEVEL_DISPLAY_LABELS:
            raise RuntimeError(f"CONFLUENCE_LEVEL_GROUPS: {_name} has no display label")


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
