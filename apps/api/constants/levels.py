"""
Centralized Level Registry — single source of truth for structural levels.

Both data_availability.py and _level_tiers.py import from here.
If a level appears in a tier but not in a source, import raises RuntimeError.
"""

# Source -> expected levels (for data availability checking)
LEVEL_SOURCES: dict[str, list[str]] = {
    "KDL": [
        "prior_rth_high",
        "prior_rth_low",
        "settlement",
        "on_high",
        "on_low",
        "prior_halfback",
    ],
    "MPL": ["val", "vah", "poc"],
    "MA": ["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
    "RVW": ["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
    "2DVW": ["2dvw"],
}

# Source classification for overall severity
PRIMARY_SOURCES: frozenset[str] = frozenset({"KDL", "MPL"})
SECONDARY_SOURCES: frozenset[str] = frozenset({"MA", "RVW", "2DVW"})

# Dynamic sources: check staleness during market hours
DYNAMIC_SOURCES: frozenset[str] = frozenset({"MA", "RVW", "2DVW"})

# Level tiers for KL TP resolution and Level Congestion gate
TIER_1_LEVELS: frozenset[str] = frozenset({"D8EMA", "D21EMA", "D50EMA", "D200EMA"})
TIER_2_LEVELS: frozenset[str] = frozenset({"prior_rth_high", "prior_rth_low", "settlement"})
TIER_3_LEVELS: frozenset[str] = frozenset(
    {
        "on_high",
        "on_low",
        "prior_halfback",
        "poc",
        "vah",
        "val",
        "rvw_w",
        "rvw_m",
        "rvw_q",
        "rvw_y",
        "2dvw",
    }
)
TIER_4_LEVELS: frozenset[str] = frozenset({"rvw_d", "rvw_dalt"})
ALL_TIERED_LEVELS: frozenset[str] = TIER_1_LEVELS | TIER_2_LEVELS | TIER_3_LEVELS | TIER_4_LEVELS

# Import-time validation: every tiered level must be in a registered source
_all_registered = {name for names in LEVEL_SOURCES.values() for name in names}
_unregistered = ALL_TIERED_LEVELS - _all_registered
if _unregistered:
    raise RuntimeError(
        f"Levels in tier system but not in LEVEL_SOURCES: {_unregistered}. "
        f"Add them to the appropriate source in constants/levels.py"
    )
