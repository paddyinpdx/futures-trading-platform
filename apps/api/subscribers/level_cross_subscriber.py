"""Level-cross detector — announces when live price crosses a key structural level.

Subscribes to PriceUpdatedEvent (LIVE ONLY). Keeps the last price per ticker and,
on each (throttled) tick, checks whether price straddled any of the enabled
level-cross levels (prior RTH/ON high-low, settlement, POC, VAH/VAL, prior halfback)
since the previous tick. Each level is a Notifications event (level_cross.*); if TTS
or push is enabled for it, a direction-aware heads-up fires.

Hysteresis: after firing on a level it disarms until price moves `rearm_pts` away, so
price loitering on a level doesn't spam. Levels are read from the `levels` table
(latest per name), stale prior-day levels are ignored. Advisory only — never trades.
Design: plans/notifications-ui.md.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Callable, Optional

import asyncpg

from events.types import PriceUpdatedEvent
from repositories.levels import LevelRepository
from schemas.notifications import LEVEL_CROSS_MAP, EventNotify
from services.notification_preferences import get_notification_preferences, send_event_push
from services.tts_service import announce
from utils.instruments import point_scale
from utils.logger import log_error
from utils.ticker import normalize_ticker

_EVAL_INTERVAL_S = 2.0  # throttle: at most one evaluation per ticker per 2s
# All target levels are PRIOR_DAY_LEVELS (refreshed ~15:05 PT); ignore anything older
# than ~30h (the STALE_THRESHOLD_PRIOR_DAY_LEVELS semantics), never the 5-min dynamic rule.
_MAX_LEVEL_AGE_MIN = 30 * 60
_REARM_PTS = 10.0  # NQ points price must retreat from a level before it re-arms
_ALL_LEVELS_DISTANCE = 1e9  # get_levels_near_price with a huge threshold = all latest levels


def _age_minutes(created: datetime, now: datetime) -> float:
    return (now - created.astimezone(timezone.utc)).total_seconds() / 60.0


class LevelCrossSubscriber:
    """Fires advisory TTS/push when price crosses an enabled key level."""

    def __init__(self, get_db_pool: Callable[[], Optional[asyncpg.Pool]]) -> None:
        self.get_db_pool = get_db_pool
        self._last_px: dict[str, float] = {}
        self._armed: dict[tuple[str, str], bool] = {}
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
            prefs = get_notification_preferences()
            if prefs is None:
                return
            config = await prefs.config()

            # name -> (event_id, EventNotify) for every level with TTS or push on.
            watched: dict[str, tuple[str, EventNotify]] = {}
            for event_id, (_source, name) in LEVEL_CROSS_MAP.items():
                ev = config.events.get(event_id)
                if ev is not None and (ev.tts or ev.push):
                    watched[name] = (event_id, ev)
            if not watched:
                return

            rows = await LevelRepository(pool).get_levels_near_price(
                ticker, event.price, _ALL_LEVELS_DISTANCE
            )
            now = datetime.now(timezone.utc)
            level_prices: dict[str, tuple[float, str]] = {}
            for row in rows:
                name = row.get("name")
                if name not in watched:
                    continue
                created = row.get("timestamp")
                if (
                    isinstance(created, datetime)
                    and _age_minutes(created, now) > _MAX_LEVEL_AGE_MIN
                ):
                    continue
                label = str(row.get("display_name") or name)
                level_prices[name] = (float(row["price"]), label)

            prev_px = self._last_px.get(ticker)
            self._last_px[ticker] = event.price
            if prev_px is None:
                return

            rearm = _REARM_PTS * point_scale(ticker)

            for name, (lvl_price, label) in level_prices.items():
                event_id, ev = watched[name]
                key = (ticker, name)
                armed = self._armed.get(key, True)

                crossed_up = prev_px < lvl_price <= event.price
                crossed_down = prev_px > lvl_price >= event.price
                if (crossed_up or crossed_down) and armed:
                    self._armed[key] = False
                    direction = "above" if crossed_up else "below"
                    await self._fire(event_id, ev, ticker, label, direction, event.price)
                elif not armed and abs(event.price - lvl_price) >= rearm:
                    self._armed[key] = True
        except Exception as e:  # noqa: BLE001 — detection must never break the price stream
            log_error(f"Level-cross detector error: {e}")

    async def _fire(
        self,
        event_id: str,
        ev: EventNotify,
        ticker: str,
        label: str,
        direction: str,
        price: float,
    ) -> None:
        if ev.tts:
            announce(f"{ticker} crossing {direction} {label} at {price:.2f}", icons="📏")
        if ev.push:
            await send_event_push(
                event_id, f"{ticker} crossed {direction} {label}", f"at {price:.2f}"
            )
