"""Instrument-aware distance scaling.

The key-level tier system + KL-TP resolver were removed (fixed TPs are the
only production TP mode). This module retains only the per-ticker distance
multiplier, still used by zone-health sizing (`_zone_health_tracker`) and
backfill distance scaling (`routers/alerts_backfill`).
"""

from utils.instruments import get_contract_multiplier

# MES is the baseline instrument — all distance constants are in MES points.
_MES_MULTIPLIER = 5  # $/point for MES


def distance_multiplier_for_ticker(ticker: str) -> float:
    """Return the multiplier to scale MES-baseline distances for a given ticker.

    MES ($5/pt) → 1.0, MNQ ($2/pt) → 2.5.  Derived from contract multipliers
    so new instruments are handled automatically.
    """
    if not ticker:
        return 1.0
    mult = get_contract_multiplier(ticker)
    if mult <= 0 or mult == _MES_MULTIPLIER:
        return 1.0
    return _MES_MULTIPLIER / mult
