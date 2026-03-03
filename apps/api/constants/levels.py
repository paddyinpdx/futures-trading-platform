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
    "POC": ["poc", "vah", "val"],
    "RVW": ["rvw_m", "rvw_q", "rvw_y"],
}

# Computed levels — auto-calculated from price data, never stored in DB.
# Keyed by source for UI display (e.g., "MA: auto-calculated").
COMPUTED_LEVELS_BY_SOURCE: dict[str, list[str]] = {
    "MA": ["D8EMA", "D21EMA", "D50SMA", "D200SMA"],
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
# Without these, the 200-day EMA needs years of history to converge.
# Monthly seeds correct for drift between our 4PM-ET close and TV's settlement price.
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
    "D21EMA": [
        (date(2025, 1, 2), 6256.09),
        (date(2025, 2, 3), 6267.64),
        (date(2025, 3, 3), 6243.87),
        (date(2025, 4, 1), 5913.75),
        (date(2025, 5, 1), 5681.88),
        (date(2025, 6, 2), 5999.68),
        (date(2025, 7, 1), 6227.60),
        (date(2025, 8, 4), 6444.17),
        (date(2025, 9, 2), 6555.86),
        (date(2025, 10, 1), 6729.28),
        (date(2025, 11, 3), 6860.11),
        (date(2025, 12, 1), 6832.22),
        (date(2026, 1, 2), 6906.49),
        (date(2026, 2, 2), 6962.51),
        (date(2026, 2, 19), 6919.31),
    ],
    "D50SMA": [
        (date(2025, 1, 2), 6233.95),
        (date(2025, 2, 3), 6245.13),
        (date(2025, 3, 3), 6252.26),
        (date(2025, 4, 1), 6034.16),
        (date(2025, 5, 1), 5787.99),
        (date(2025, 6, 2), 5924.29),
        (date(2025, 7, 1), 6103.00),
        (date(2025, 8, 4), 6315.45),
        (date(2025, 9, 2), 6457.92),
        (date(2025, 10, 1), 6618.67),
        (date(2025, 11, 3), 6757.50),
        (date(2025, 12, 1), 6794.55),
        (date(2026, 1, 2), 6863.46),
        (date(2026, 2, 2), 6922.30),
        (date(2026, 2, 19), 6914.94),
    ],
    "D200SMA": [
        (date(2025, 1, 2), 5942.73),
        (date(2025, 2, 3), 5999.77),
        (date(2025, 3, 3), 6046.19),
        (date(2025, 4, 1), 6014.71),
        (date(2025, 5, 1), 5931.64),
        (date(2025, 6, 2), 5948.05),
        (date(2025, 7, 1), 6000.64),
        (date(2025, 8, 4), 6091.36),
        (date(2025, 9, 2), 6180.36),
        (date(2025, 10, 1), 6284.66),
        (date(2025, 11, 3), 6395.10),
        (date(2025, 12, 1), 6473.10),
        (date(2026, 1, 2), 6556.78),
        (date(2026, 2, 2), 6631.62),
        (date(2026, 2, 19), 6665.01),
    ],
}

# Source classification for overall severity
PRIMARY_SOURCES: frozenset[str] = frozenset({"KDL", "POC"})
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

# RTH session levels — stored on day N but relevant for trading on day N+1.
# Single source of truth for which levels have day-shift freshness semantics.
RTH_SESSION_LEVELS: frozenset[str] = frozenset(
    {"prior_rth_high", "prior_rth_low", "settlement", "prior_halfback"}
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
