"""DB-bound entry gates for confirmed HTF mean-reversion reversals.

The indicator confirms the reversal in-Pine; Keryx applies the two cross-cutting
context gates that need DB access (so they can't live in the indicator):

- **FVG-overlap** — skip a confirmed reversal when a same-direction FVGREV alert
  fired in the trailing window (don't stack a reversion onto a fresh FVG setup).
- **Source-dedup** — skip when a same-direction LRCTAG/HTFPVTSWP trade already
  opened in the trailing window.

Relocated from the deleted `services/htfmr/` state machine (`setup.check_fvg_overlap`
+ `monitor._dedup_blocks_trigger`); run by the qualifier for confirmed reversals.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional
from uuid import UUID

import asyncpg

from repositories.alerts import AlertRepository
from repositories.trades import TradeRepository
from services.trading._dir_change_filter import HTF_MEAN_REVERSION_SOURCES


def direction_blocks(enabled_directions: list[str], direction: str) -> bool:
    """True if this source may not open in the alert's direction.

    Exploits the HTF directional skew — e.g. LRCTAG longs are near-dead-weight
    while shorts carry the edge, so a bear-only config blocks bullish reversals.
    """
    return direction not in enabled_directions


async def fvg_overlap_blocks(
    db_pool: asyncpg.Pool,
    *,
    ticker: str,
    direction: str,
    alert_ts: datetime,
    lookback_hr: float,
) -> bool:
    """True if a same-direction FVGREV alert fired in the trailing `lookback_hr`."""
    if lookback_hr <= 0:
        return False
    window_start = alert_ts - timedelta(hours=lookback_hr)
    return await AlertRepository(db_pool).has_recent_directional_alert(
        source="FVGREV",
        ticker=ticker,
        bias=direction,
        window_start=window_start,
        window_end=alert_ts,
    )


async def source_dedup_blocks(
    db_pool: asyncpg.Pool,
    *,
    ticker: str,
    direction: str,
    alert_ts: datetime,
    window_min: float,
    backtest_run_id: Optional[UUID],
) -> bool:
    """True if a same-direction LRCTAG/HTFPVTSWP trade opened in the trailing
    `window_min` minutes. Scoped to `backtest_run_id` so live/BT and BT/BT
    pools don't dedup against each other."""
    if window_min <= 0:
        return False
    cutoff = alert_ts - timedelta(minutes=window_min)
    trade_direction = "long" if direction == "bullish" else "short"
    return await TradeRepository(db_pool).has_recent_trade_from_sources(
        ticker=ticker,
        direction=trade_direction,
        sources=list(HTF_MEAN_REVERSION_SOURCES),
        opened_after=cutoff,
        backtest_run_id=backtest_run_id,
    )
