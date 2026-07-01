"""Level-proximity detector — announces when live price comes within N points of a
key structural level.

Subscribes to PriceUpdatedEvent (LIVE ONLY). On each (throttled) tick it checks the
distance from price to every enabled level-cross level (KDL structural, VPL composite
POC/VAH/VAL, daily MAs, rolling VWAPs + σ-bands, 2-day VWAP) and fires when price is
within `level_cross_within_pts` (MNQ pts, auto-scaled by ticker). Each level is a
Notifications event (level_cross.*); if TTS or push is enabled for it, a side-aware
heads-up fires. This is the native replacement for the indicators' old "approaching"
alerts.

Hysteresis: after firing it disarms until price backs off beyond the band + `rearm_pts`,
so loitering near a level doesn't spam. Levels are read from the `levels` table (latest
per name), stale ones are ignored. Advisory only — never trades.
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
# Ignore levels older than ~30h. Prior-day structural levels refresh ~15:05 PT (well
# inside this); dynamic VWAPs stream every 5m so are always fresh — the gate only trips
# on a feed that has genuinely gone dark (e.g. an expired 2DVW alert).
_MAX_LEVEL_AGE_MIN = 30 * 60
_REARM_PTS = 10.0  # NQ points beyond the proximity band price must retreat before re-arm
_ALL_LEVELS_DISTANCE = 1e9  # get_levels_near_price with a huge threshold = all latest levels


def _age_minutes(created: datetime, now: datetime) -> float:
    return (now - created.astimezone(timezone.utc)).total_seconds() / 60.0


class LevelCrossSubscriber:
    """Fires advisory TTS/push when price crosses an enabled key level."""

    def __init__(self, get_db_pool: Callable[[], Optional[asyncpg.Pool]]) -> None:
        self.get_db_pool = get_db_pool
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

            scale = point_scale(ticker)
            within = config.level_cross_within_pts * scale
            rearm = within + _REARM_PTS * scale

            for name, (lvl_price, label) in level_prices.items():
                event_id, ev = watched[name]
                key = (ticker, name)
                armed = self._armed.get(key, True)
                dist = abs(event.price - lvl_price)

                if dist <= within and armed:
                    self._armed[key] = False
                    side = "above" if event.price >= lvl_price else "below"
                    await self._fire(event_id, ev, ticker, label, side, event.price)
                elif not armed and dist > rearm:
                    self._armed[key] = True
        except Exception as e:  # noqa: BLE001 — detection must never break the price stream
            log_error(f"Level-cross detector error: {e}")

    async def _fire(
        self,
        event_id: str,
        ev: EventNotify,
        ticker: str,
        label: str,
        side: str,
        price: float,
    ) -> None:
        if ev.tts:
            announce(f"{ticker} approaching {label} from {side} at {price:.2f}", icons="📏")
        if ev.push:
            await send_event_push(
                event_id, f"{ticker} approaching {label} ({side})", f"at {price:.2f}"
            )
