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

Confluence: when two or more announcing levels sit within `level_cross_confluence_pts` of
each other, they're spoken as one "confluence of levels" heads-up (with the cluster's average
price when prices are enabled) instead of one announcement per level. `level_cross_min_confluence`
suppresses clusters smaller than the threshold — except a hardcoded set of always-announce key
levels (prior RTH high/low and overnight high/low) that fire even alone. Each
clustered level's arm + cooldown state still updates as if it had fired on its own.

Special-case levels (`SPECIAL_LEVEL_CROSS_NAMES` — settlement, prior RTH POC) are the
owner's overnight magnets and bypass all four knobs above: they use a tight touch band
(5 NQ pts / 1 ES pt), announce only inside a PT wall-clock window (default 15:00–22:00,
abutting the push quiet window so a `waking` P1 is never downgraded), carry a 1-hour
absolute cooldown with no move-based bypass, and are exempt from min_confluence so a solo
touch still speaks. Cooldowns are monotonic-clock, so an API restart clears them.
Design: plans/notifications-ui.md, plans/tf-push-confluence-tts-and-wick-migration.md.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from datetime import time as time_of_day  # `time` is the stdlib module imported above
from typing import Callable, NamedTuple, Optional

import asyncpg

from events.types import PriceUpdatedEvent
from repositories.levels import LevelRepository
from schemas.notifications import LEVEL_CROSS_MAP, SPECIAL_LEVEL_CROSS_NAMES, EventNotify
from services.notification_preferences import get_notification_preferences, send_event_push
from services.tts_service import announce
from utils.instruments import is_nq_family, point_scale
from utils.logger import log_error
from utils.ticker import normalize_ticker
from utils.time import now_pt

_EVAL_INTERVAL_S = 2.0  # throttle: at most one evaluation per ticker per 2s
# Ignore levels older than ~30h. Prior-day structural levels refresh ~15:05 PT (well
# inside this); dynamic VWAPs stream every 5m so are always fresh — the gate only trips
# on a feed that has genuinely gone dark (e.g. an expired 2DVW alert).
_MAX_LEVEL_AGE_MIN = 30 * 60
_REARM_PTS = 10.0  # NQ points beyond the proximity band price must retreat before re-arm
_ALL_LEVELS_DISTANCE = 1e9  # get_levels_near_price with a huge threshold = all latest levels

# Levels important enough to always announce on a cross, even alone — min_confluence
# never suppresses these (owner's hardcoded exceptions). levels.name values: prior RTH
# high/low and overnight high/low, plus the special-case levels (whose whole point is a
# solo touch announcement).
_CONFLUENCE_EXEMPT_NAMES = (
    frozenset({"prior_rth_high", "prior_rth_low", "on_high", "on_low"}) | SPECIAL_LEVEL_CROSS_NAMES
)


def _age_minutes(created: datetime, now: datetime) -> float:
    return (now - created.astimezone(timezone.utc)).total_seconds() / 60.0


def _parse_hhmm(value: str) -> time_of_day:
    hour, _, minute = value.partition(":")
    return time_of_day(int(hour), int(minute))


def _in_window(now: time_of_day, start: str, end: str) -> bool:
    """PT wall-clock membership in [start, end). Handles a window that wraps midnight,
    since both bounds are operator-editable."""
    lo, hi = _parse_hhmm(start), _parse_hhmm(end)
    if lo <= hi:
        return lo <= now < hi
    return now >= lo or now < hi


class _LevelHit(NamedTuple):
    name: str
    event_id: str
    price: float
    label: str
    ev: EventNotify


def _cluster(hits: list[_LevelHit], within_pts: float) -> list[list[_LevelHit]]:
    """Single-linkage grouping of price-sorted hits: consecutive levels no more than
    `within_pts` apart join the same confluence cluster."""
    clusters: list[list[_LevelHit]] = []
    for hit in hits:
        if clusters and hit.price - clusters[-1][-1].price <= within_pts:
            clusters[-1].append(hit)
        else:
            clusters.append([hit])
    return clusters


class LevelCrossSubscriber:
    """Fires advisory TTS/push when price crosses an enabled key level."""

    def __init__(self, get_db_pool: Callable[[], Optional[asyncpg.Pool]]) -> None:
        self.get_db_pool = get_db_pool
        self._armed: dict[tuple[str, str], bool] = {}
        self._last_eval: dict[str, float] = {}
        self._last_fire: dict[tuple[str, str], tuple[float, float]] = {}  # key -> (mono ts, px)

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
            rearm_margin = _REARM_PTS * scale
            cooldown_s = config.level_cross_cooldown_min * 60.0
            cooldown_move = config.level_cross_cooldown_move_pts * scale
            confluence = config.level_cross_confluence_pts * scale
            min_confluence = config.level_cross_min_confluence
            include_price = config.level_cross_include_price_in_tts

            # Special-case levels: a tighter touch band (explicit per family — the 0.4x
            # point scale would turn 5 NQ pts into 2 ES pts, not the 1 the owner wants),
            # a PT wall-clock window, and a long cooldown with no move-based bypass.
            special_within = (
                config.level_cross_special_within_mnq_pts
                if is_nq_family(ticker)
                else config.level_cross_special_within_mes_pts
            )
            special_cooldown_s = config.level_cross_special_cooldown_min * 60.0
            special_open = _in_window(
                now_pt().time(),
                config.level_cross_special_start,
                config.level_cross_special_end,
            )

            # First pass: arm/disarm + cooldown gate, identical per-level semantics to before,
            # but instead of announcing inline we collect the levels that WOULD announce this
            # tick. A level that clusters with others still had its arm + cooldown state updated
            # here exactly as if it fired alone (owner's requirement).
            hits: list[_LevelHit] = []
            for name, (lvl_price, label) in level_prices.items():
                event_id, ev = watched[name]
                special = name in SPECIAL_LEVEL_CROSS_NAMES

                # Outside the window a special level is skipped before the arm/disarm check,
                # not disarmed — so price already resting on settlement when the window opens
                # fires on the next tick rather than being swallowed as "already seen".
                if special and not special_open:
                    continue

                key = (ticker, name)
                armed = self._armed.get(key, True)
                dist = abs(event.price - lvl_price)
                band = special_within if special else within

                if dist <= band and armed:
                    self._armed[key] = False
                    # Per-level time cooldown, on top of the proximity re-arm: silently
                    # disarm (still requires a retreat to re-arm) but skip the announcement
                    # if this level fired within the cooldown window — UNLESS price has moved
                    # cooldown_move pts from the last fire (a genuinely new swing). Special
                    # levels get no such bypass: their hour is absolute.
                    prev = self._last_fire.get(key)
                    cooldown = special_cooldown_s if special else cooldown_s
                    if cooldown > 0 and prev is not None and (mono - prev[0]) < cooldown:
                        moved_enough = (
                            not special
                            and cooldown_move > 0
                            and abs(event.price - prev[1]) >= cooldown_move
                        )
                        if not moved_enough:
                            continue
                    self._last_fire[key] = (mono, event.price)
                    hits.append(_LevelHit(name, event_id, lvl_price, label, ev))
                elif not armed and dist > band + rearm_margin:
                    self._armed[key] = True

            # Second pass: cluster the announcing levels whose prices sit within `confluence`
            # pts of each other (single-linkage on the sorted list), then speak once per cluster.
            # A cluster smaller than min_confluence is skipped (its members' arm/cooldown state
            # was still updated above) so only clusters that meet the threshold announce — UNLESS
            # it contains an always-announce level (prior RTH high/low, composite/prior POC-VAH-VAL),
            # which is exempt from the confluence requirement.
            hits.sort(key=lambda h: h.price)
            for cluster in _cluster(hits, confluence):
                exempt = any(h.name in _CONFLUENCE_EXEMPT_NAMES for h in cluster)
                if len(cluster) < min_confluence and not exempt:
                    continue
                await self._announce(cluster, ticker, event.price, include_price)
        except Exception as e:  # noqa: BLE001 — detection must never break the price stream
            log_error(f"Level-cross detector error: {e}")

    async def _announce(
        self, cluster: list[_LevelHit], ticker: str, price: float, include_price: bool
    ) -> None:
        tts_on = any(h.ev.tts for h in cluster)
        push_on = any(h.ev.push for h in cluster)

        avg = sum(h.price for h in cluster) / len(cluster)
        side = "above" if price >= avg else "below"

        if len(cluster) == 1:
            h = cluster[0]
            at = f" at {price:.2f}" if include_price else ""
            tts_text = f"{ticker} approaching {h.label} from {side}{at}"
            push_title = f"{ticker} approaching {h.label} ({side})"
            push_body = f"at {price:.2f}"
        else:
            names = ", ".join(h.label for h in cluster)
            around = f" around {avg:.2f}" if include_price else ""
            tts_text = f"{ticker} approaching a confluence of levels{around} from {side}: {names}"
            push_title = f"{ticker} approaching a confluence of levels ({side})"
            push_body = f"{names} — around {avg:.2f}"

        if tts_on:
            announce(tts_text, icons="📏")
        if push_on:
            # Route the push off the first push-enabled member (channel is always "alerts"
            # for level-cross; its priority carries the notification).
            event_id = next((h.event_id for h in cluster if h.ev.push), cluster[0].event_id)
            await send_event_push(event_id, push_title, push_body)
