"""
Centralized Level Registry — single source of truth for structural levels.

Both data_availability.py and _level_tiers.py import from here.
If a level appears in a tier but not in a registered source or computed set,
import raises RuntimeError.
"""

from datetime import date

# Source -> expected levels (for data availability checking via DB)
# Only includes levels that come from TradingView alerts and are stored in DB.
# Computed levels (daily MAs, daily/alt/weekly VWAPs, 2DVW) are in COMPUTED_LEVELS_BY_SOURCE.
LEVEL_SOURCES: dict[str, list[str]] = {
    "KDL": [
        "prior_rth_high",
        "prior_rth_low",
        "settlement",
        "on_high",
        "on_low",
        "prior_halfback",
    ],
    "VPL": ["vah", "poc", "val"],
    "RVW": ["rvw_m", "rvw_q", "rvw_y"],
    "MA": ["D21EMA", "D50SMA", "D200SMA"],
}

# Computed levels — auto-calculated from price data, never stored in DB.
# Keyed by source for UI display (e.g., "MA: auto-calculated").
# Note: D21EMA, D50SMA, D200SMA moved to LEVEL_SOURCES["MA"] (DB-sourced from TradingView).
COMPUTED_LEVELS_BY_SOURCE: dict[str, list[str]] = {
    "MA": ["D8EMA"],
    "RVW": ["rvw_d", "rvw_dalt", "rvw_w"],
    "2DVW": ["2dvw"],
}

# Computed intraday MAs — derived from price data, never stored in DB.
COMPUTED_MA_LEVELS: frozenset[str] = frozenset({"5m8EMA", "5m21EMA"})

# Computed VWAP levels — derived from price+volume data, replacing stale TV snapshots.
# Daily VWAP anchors at 21:00 PST (midnight ET), alt at 15:00 PST (Globex open).
COMPUTED_VWAP_LEVELS: frozenset[str] = frozenset(
    {
        "rvw_d",
        "rvw_dalt",
        "rvw_w",
        "rvw_dp1",
        "rvw_dp2",
        "rvw_dp3",
        "rvw_dm1",
        "rvw_dm2",
        "rvw_dm3",
        "2dvw",
        "2D",  # Legacy DB name for 2-day VWAP
    }
)

# Seed values for daily EMA computation — TV's known values to bootstrap computation.
# Only D8EMA remains computed; D21EMA/D50SMA/D200SMA are now DB-sourced from TradingView.
# The latest seed present in the daily closes list is used as the starting point.
# TV logs on the 1st of each month; weekend/holiday dates shifted +1 to next trading day.
DAILY_EMA_SEEDS: dict[str, list[tuple[date, float]]] = {
    "D8EMA": [
        (date(2025, 1, 2), 6212.33),  # TV Jan 1 → shifted to Jan 2
        (date(2025, 2, 3), 6290.36),  # TV Feb 2 (Sun) → Mon
        (date(2025, 3, 3), 6189.94),  # TV Mar 2 (Sun) → Mon
        (date(2025, 4, 1), 5840.25),
        (date(2025, 5, 1), 5739.14),
        (date(2025, 6, 2), 6079.98),  # TV Jun 1 (Sun) → Mon
        (date(2025, 7, 1), 6317.25),
        (date(2025, 8, 4), 6479.26),  # TV Aug 3 (Sun) → Mon
        (date(2025, 9, 2), 6581.50),
        (date(2025, 10, 1), 6781.87),
        (date(2025, 11, 3), 6922.44),  # TV Nov 2 (Sun) → Mon
        (date(2025, 12, 1), 6850.47),
        (date(2026, 1, 2), 6922.15),  # TV Jan 1 (holiday) → Jan 2
        (date(2026, 2, 2), 6980.02),  # TV Feb 1 (Sun) → Mon
        (date(2026, 2, 19), 6900.03),
    ],
}

# Source classification for overall severity
PRIMARY_SOURCES: frozenset[str] = frozenset({"KDL", "VPL"})
SECONDARY_SOURCES: frozenset[str] = frozenset({"RVW"})  # Only DB-sourced VWAPs remain

# Dynamic sources: check staleness during market hours.
# RVW removed — remaining DB-sourced VWAPs (M/Q/Y) update once daily,
# so a 5-minute staleness threshold is inappropriate.
DYNAMIC_SOURCES: frozenset[str] = frozenset()

# Level tiers for KL TP resolution and Level Congestion gate
TIER_1_LEVELS: frozenset[str] = frozenset({"D8EMA", "D21EMA", "D50SMA", "D200SMA"})
TIER_2_LEVELS: frozenset[str] = frozenset(
    {"prior_rth_high", "prior_rth_low", "settlement", "poc", "vah", "val"}
)
TIER_3_LEVELS: frozenset[str] = frozenset(
    {
        "on_high",
        "on_low",
        "prior_halfback",
        "rvw_w",
        "rvw_m",
        "rvw_q",
        "rvw_y",
        "2dvw",
    }
)
TIER_4_LEVELS: frozenset[str] = frozenset({"rvw_d", "rvw_dalt"})
ALL_TIERED_LEVELS: frozenset[str] = TIER_1_LEVELS | TIER_2_LEVELS | TIER_3_LEVELS | TIER_4_LEVELS

# Prior-day levels — stored on day N but relevant for trading on day N+1.
# Includes RTH structural levels (KDL) and volume profile levels (VPL),
# both generated after RTH close (~15:00 PT).
# Single source of truth for which levels have day-shift freshness semantics.
PRIOR_DAY_LEVELS: frozenset[str] = frozenset(
    {"prior_rth_high", "prior_rth_low", "settlement", "prior_halfback", "poc", "vah", "val"}
)

# Import-time validation: every tiered level must be in a registered source OR computed set
_all_registered = (
    {name for names in LEVEL_SOURCES.values() for name in names}
    | {name for names in COMPUTED_LEVELS_BY_SOURCE.values() for name in names}
    | COMPUTED_MA_LEVELS
    | COMPUTED_VWAP_LEVELS
)
_unregistered = ALL_TIERED_LEVELS - _all_registered
if _unregistered:
    raise RuntimeError(
        f"Levels in tier system but not in LEVEL_SOURCES/COMPUTED_*_LEVELS: {_unregistered}. "
        f"Add them to the appropriate source in constants/levels.py"
    )
