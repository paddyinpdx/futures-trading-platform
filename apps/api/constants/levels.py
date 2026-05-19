"""
Centralized Level Registry — single source of truth for structural levels.

Both data_availability.py and _level_tiers.py import from here.
If a level appears in a tier but not in a registered source or computed set,
import raises RuntimeError.
"""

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
    "VPL": ["vah", "poc", "val"],
    "RVW": ["rvw_d", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
    "MA": ["D8EMA", "D21EMA", "D50SMA", "D200SMA"],
    "2DVW": ["2dvw"],
    "SG": [
        # SpotGamma gamma-derived levels (paste-driven from SG TV export string).
        # Pivot is the user's manual SPX value, projected per-ticker.
        "sg_vt",
        "sg_pivot",
        "sg_implied_move_high",
        "sg_implied_move_low",
        "sg_call_wall",
        "sg_put_wall",
        "sg_zero_gamma",
        "sg_combo_1",
        "sg_combo_2",
        "sg_combo_3",
        "sg_combo_4",
        "sg_large_gamma_1",
        "sg_large_gamma_2",
        "sg_large_gamma_3",
        "sg_large_gamma_4",
    ],
}

# Computed levels — auto-calculated from price data, never stored in DB.
# Keyed by source for UI display (e.g., "MA: auto-calculated").
# Note: All daily MAs and VWAPs moved to LEVEL_SOURCES (DB-sourced from TradingView).
COMPUTED_LEVELS_BY_SOURCE: dict[str, list[str]] = {}

# Computed intraday MAs — derived from price data, never stored in DB.
COMPUTED_MA_LEVELS: frozenset[str] = frozenset({"5m8EMA", "5m21EMA"})

# All daily MAs are now DB-sourced from TradingView. No seeds needed.
DAILY_EMA_SEEDS: dict[str, list[tuple[date, float]]] = {}

# Short-period VWAPs that update every 5-min bar (eligible for dynamic trade updates)
SHORT_PERIOD_VWAP_LEVELS: frozenset[str] = frozenset({"rvw_d", "2dvw"})

# Source classification for overall severity
PRIMARY_SOURCES: frozenset[str] = frozenset({"KDL", "VPL"})
SECONDARY_SOURCES: frozenset[str] = frozenset({"RVW", "2DVW"})

# Dynamic sources: check staleness during market hours.
# D/W VWAPs and 2DVW stream every 5m bar from TV, but M/Q/Y update once daily.
# Mixed cadence makes a single staleness threshold inappropriate for RVW.
DYNAMIC_SOURCES: frozenset[str] = frozenset()

# Level tiers for KL TP resolution
TIER_1_LEVELS: frozenset[str] = frozenset(
    {
        "D8EMA",
        "D21EMA",
        "D50SMA",
        "D200SMA",
        # SpotGamma Tier-1 — gamma-derived primary regime levels
        "sg_vt",
        "sg_pivot",
        "sg_implied_move_high",
        "sg_implied_move_low",
        "sg_call_wall",
        "sg_put_wall",
        "sg_zero_gamma",
    }
)
TIER_2_LEVELS: frozenset[str] = frozenset(
    {
        "prior_rth_high",
        "prior_rth_low",
        "settlement",
        "poc",
        "vah",
        "val",
        # SpotGamma Tier-2 — strong combined-gamma S/R + primary proximity gammas
        "sg_combo_1",
        "sg_combo_2",
        "sg_large_gamma_1",
        "sg_large_gamma_2",
    }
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
        # SpotGamma Tier-3 — weaker combined-gamma S/R + secondary proximity gammas
        "sg_combo_3",
        "sg_combo_4",
        "sg_large_gamma_3",
        "sg_large_gamma_4",
    }
)
TIER_4_LEVELS: frozenset[str] = frozenset({"rvw_d"})
ALL_TIERED_LEVELS: frozenset[str] = TIER_1_LEVELS | TIER_2_LEVELS | TIER_3_LEVELS | TIER_4_LEVELS

# Overnight-session levels — require a preceding overnight session.
# Sunday Globex open has no overnight (market closed Saturday), so these
# levels won't exist for Sunday dates.
OVERNIGHT_LEVELS: frozenset[str] = frozenset({"on_high", "on_low"})

# Prior-day levels — stored on day N but relevant for trading on day N+1.
# Includes RTH structural levels (KDL), volume profile levels (VPL),
# daily MAs (MA), and longer-period VWAPs (M/Q/Y) — all sent once daily at close.
# Single source of truth for which levels have day-shift freshness semantics.
PRIOR_DAY_LEVELS: frozenset[str] = frozenset(
    {
        "prior_rth_high",
        "prior_rth_low",
        "settlement",
        "prior_halfback",
        "poc",
        "vah",
        "val",
        "D8EMA",
        "D21EMA",
        "D50SMA",
        "D200SMA",
        "rvw_m",
        "rvw_q",
        "rvw_y",
        # SpotGamma levels share KDL's same-day-or-prior-day freshness window:
        # paste-driven, arrive ~06:40 PT for the current trading day. 30-hour
        # staleness in data_availability matches "treat like KDL" intent.
        "sg_vt",
        "sg_pivot",
        "sg_implied_move_high",
        "sg_implied_move_low",
        "sg_call_wall",
        "sg_put_wall",
        "sg_zero_gamma",
        "sg_combo_1",
        "sg_combo_2",
        "sg_combo_3",
        "sg_combo_4",
        "sg_large_gamma_1",
        "sg_large_gamma_2",
        "sg_large_gamma_3",
        "sg_large_gamma_4",
    }
)

# Import-time validation: every tiered level must be in a registered source OR computed set
_all_registered = (
    {name for names in LEVEL_SOURCES.values() for name in names}
    | {name for names in COMPUTED_LEVELS_BY_SOURCE.values() for name in names}
    | COMPUTED_MA_LEVELS
)
_unregistered = ALL_TIERED_LEVELS - _all_registered
if _unregistered:
    raise RuntimeError(
        f"Levels in tier system but not in LEVEL_SOURCES/COMPUTED_*_LEVELS: {_unregistered}. "
        f"Add them to the appropriate source in constants/levels.py"
    )
