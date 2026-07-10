"""Opening-gap fill detector — marks a gap filled the moment price reaches its level.

Subscribes to PriceUpdatedEvent (LIVE ONLY). `key-daily-levels.pine` reports the
overnight gap at the 06:30 bar; nothing then watched price to see whether it closed.

Until this existed, `gaps.filled_at` never meant "price reached the level". The only
writer was `store_gap`'s retire-the-previous-gap UPDATE, so every value was really
"a later session started" — a gap that filled at 07:16 and one that never filled at
all were indistinguishable, and `GET /gaps/active` reported both as open.

A gap is filled within a tolerance band (see `gap_fill_tolerance`), and an unfilled
gap survives its session, so one pass here may close several gaps at once — including
ones opened days ago. Each publishes its own GapFilledEvent.

Frame note: PriceUpdatedEvent carries the raw contract price while `fill_price` is
TV back-adjusted. They compare directly because live always trades the front contract,
whose rollover offset is 0 — the same reason LevelCrossSubscriber compares raw price
against back-adjusted levels. Only historical contracts need the offset (see
`_backfill_gap_fills`, which replays past sessions and does apply it).
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Callable, Optional, cast

import asyncpg

from events import get_event_bus
from events.types import GapFilledEvent, PriceUpdatedEvent
from repositories.alerts import AlertRepository
from utils.logger import log_error
from utils.ticker import normalize_ticker

# Coarser than LevelCrossSubscriber's 2s: a gap fill is a bookkeeping stamp, not a
# trading decision, and this is a write on the price hot path. 10s bounds the no-op
# UPDATEs (a gap fills once a session, or never) without any state to keep in sync.
_EVAL_INTERVAL_S = 10.0


class GapFillSubscriber:
    """Stamps `gaps.filled_at` when live price reaches an open gap's fill level."""

    def __init__(self, get_db_pool: Callable[[], Optional[asyncpg.Pool]]) -> None:
        self.get_db_pool = get_db_pool
        self._last_eval: dict[str, float] = {}

    async def handle(self, event: PriceUpdatedEvent) -> None:
        if event.time_context is not None or event.backtest_run_id is not None:
            return

        pool = self.get_db_pool()
        if pool is None:
            return

        ticker = normalize_ticker(event.ticker)
        mono = time.monotonic()
        if mono - self._last_eval.get(ticker, 0.0) < _EVAL_INTERVAL_S:
            return
        self._last_eval[ticker] = mono

        try:
            # One UPDATE, direction-aware, no-ops when nothing is open. Cheaper than
            # reading the open gap first, and it can't race a concurrent store_gap.
            # It logs each fill itself.
            filled = await AlertRepository(pool).mark_filled_gaps(ticker, event.price)

            for gap in filled:
                await get_event_bus().publish(
                    "GapFilledEvent",
                    GapFilledEvent(
                        ticker=gap["ticker"],
                        distance=float(gap["distance"]),
                        direction=gap["direction"],
                        fill_price=float(gap["fill_price"]),
                        created_at=gap["created_at"],
                        # mark_filled_gaps stamps NOW() before RETURNING, so never NULL here
                        filled_at=cast(datetime, gap["filled_at"]),
                    ),
                )
        except Exception as e:  # noqa: BLE001 - a gap stamp must never kill the price path
            log_error(f"GapFillSubscriber failed for {ticker}: {e}")
