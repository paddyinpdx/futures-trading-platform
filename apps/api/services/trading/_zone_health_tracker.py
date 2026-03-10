"""
Zone Health Tracker — single source of truth for zone health.

Tracks zone health incrementally and auto-invalidates dead zones.
Maintains in-memory state synced to the DB health column on each
5-minute bar boundary.

Kill conditions (zone → DEAD):
1. HP exhaustion: health reaches 0.0 through accumulated 5m bar damage.
2. Fast traversal: price closes beyond the far edge + buffer.

Usage:
    from services.trading._zone_health_tracker import (
        ZoneHealthSubscriber,
        get_zone_health_tracker,
    )

    # In subscriber registration:
    subscriber = ZoneHealthSubscriber(get_db_pool=get_db_pool)
    event_bus.subscribe("PriceUpdatedEvent", subscriber.handle)

    # In trade creation:
    tracker = get_zone_health_tracker(ticker)
    if tracker:
        health = tracker.get_zone_health(zone_id)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Callable

import asyncpg

from utils.logger import log_debug, log_error, log_info

if TYPE_CHECKING:
    from events import PriceUpdatedEvent

# Zone depth (pts) that gives 100 starting HP — same as _level_tiers.py
_ZONE_HEALTH_DEPTH_BASELINE: float = 5.0

# 5-minute bar interval in seconds
_BAR_INTERVAL: int = 300

# Default establishment buffer (MES base points)
_DEFAULT_ESTABLISHMENT_BUFFER: float = 2.0

# Module-level tracker registry — one tracker per ticker per process.
# Isolated per OS process (backtest workers use spawn), so no cross-process
# contamination.
_trackers: dict[str, ZoneHealthTracker] = {}


def get_excluded_zone_ids(ticker: str) -> set[int] | None:
    """Get invalidated zone IDs from tracker, or None if no tracker exists.

    Used by callers of TimeContext.get_active_zones() to filter out
    zones killed by the health tracker during backtest replay.
    """
    tracker = _trackers.get(ticker)
    return tracker.invalidated_zone_ids if tracker else None


def get_zone_health_tracker(ticker: str) -> ZoneHealthTracker | None:
    """Get the active zone health tracker for a ticker.

    IMPORTANT: Do not call from PriceUpdatedEvent handlers — the tracker
    updates on the same event, so concurrent handlers may read stale data
    at 5-min bar boundaries. Only call from TradeAlertQualifiedEvent handlers
    or request/response paths (e.g., trade creation, API endpoints).
    """
    return _trackers.get(ticker)


def _clear_trackers() -> None:
    """Clear all trackers. Used in tests and backtest cleanup."""
    _trackers.clear()


# ─────────────────────────────────────────────────────────────────────
# Zone State
# ─────────────────────────────────────────────────────────────────────


@dataclass
class ZoneState:
    """In-memory per-zone state."""

    zone_id: int
    direction: str  # "demand", "supply", "support", "resistance"
    top: float
    bottom: float
    created_at: datetime
    current_hp: float  # running HP value
    starting_hp: float  # for ratio (health = current_hp / starting_hp)

    @property
    def health(self) -> float:
        if self.starting_hp <= 0:
            return 1.0
        return max(0.0, self.current_hp / self.starting_hp)

    @property
    def depth(self) -> float:
        return self.top - self.bottom


# ─────────────────────────────────────────────────────────────────────
# Zone Health Tracker
# ─────────────────────────────────────────────────────────────────────


class ZoneHealthTracker:
    """Tracks zone health incrementally and auto-invalidates dead zones.

    Single source of truth for zone health. Maintains in-memory state
    synced to the DB health column on each 5-min bar boundary.
    """

    def __init__(
        self,
        db_pool: asyncpg.Pool | None,
        ticker: str,
        *,
        backtest_mode: bool = False,
        establishment_buffer: float = _DEFAULT_ESTABLISHMENT_BUFFER,
    ):
        self._db_pool = db_pool
        self._ticker = ticker
        self._backtest_mode = backtest_mode
        self._establishment_buffer = establishment_buffer

        self._zones: dict[int, ZoneState] = {}
        self._last_5m_bucket: int = 0
        self._last_close: float = 0.0

        # Backtest-only: set of zone IDs killed during replay
        self._invalidated_zone_ids: set[int] = set()

    @property
    def invalidated_zone_ids(self) -> set[int]:
        return self._invalidated_zone_ids

    async def load_zones(self) -> None:
        """Load active zones + their health from DB. Called on startup."""
        if not self._db_pool:
            return

        rows = await self._db_pool.fetch(
            """
            SELECT id, name as direction, top_price, bottom_price, created_at, health
            FROM zones
            WHERE ticker = $1 AND invalidated_at IS NULL
            """,
            self._ticker,
        )
        for row in rows:
            zone_id = row["id"]
            top = float(row["top_price"])
            bottom = float(row["bottom_price"])
            depth = top - bottom
            if depth <= 0:
                continue

            starting_hp = self._compute_starting_hp(depth)
            db_health = float(row["health"])
            current_hp = db_health * starting_hp

            self._zones[zone_id] = ZoneState(
                zone_id=zone_id,
                direction=row["direction"],
                top=top,
                bottom=bottom,
                created_at=row["created_at"],
                current_hp=current_hp,
                starting_hp=starting_hp,
            )

        log_debug(f"ZoneHealthTracker({self._ticker}): loaded {len(self._zones)} active zones")

    def on_new_zone(
        self,
        zone_id: int,
        direction: str,
        top: float,
        bottom: float,
        created_at: datetime,
    ) -> None:
        """Called when a new zone alert creates a zone. Adds to tracking."""
        depth = top - bottom
        if depth <= 0:
            return

        starting_hp = self._compute_starting_hp(depth)
        self._zones[zone_id] = ZoneState(
            zone_id=zone_id,
            direction=direction,
            top=top,
            bottom=bottom,
            created_at=created_at,
            current_hp=starting_hp,
            starting_hp=starting_hp,
        )
        log_debug(f"ZoneHealthTracker({self._ticker}): tracking new zone {zone_id} ({direction})")

    async def on_price_tick(self, price: float, timestamp: datetime) -> list[int]:
        """Called on each price update. Checks 5m bar boundaries.

        Returns list of zone IDs that were invalidated (killed) on this tick.
        """
        self._last_close = price

        epoch = int(timestamp.timestamp())
        current_bucket = epoch - (epoch % _BAR_INTERVAL)

        if self._last_5m_bucket == 0:
            # First tick — initialize bucket, no bar to process yet
            self._last_5m_bucket = current_bucket
            return []

        if current_bucket <= self._last_5m_bucket:
            return []

        # New 5-minute bar completed — process the close
        self._last_5m_bucket = current_bucket
        close = price

        killed: list[int] = []
        health_updates: list[tuple[float, int]] = []  # (health, zone_id)

        for zone_id, zone in list(self._zones.items()):
            old_hp = zone.current_hp
            changed = False

            # Check fast-traversal kill
            if self._check_fast_traversal(zone, close):
                zone.current_hp = 0.0
                changed = True
            # Apply bar damage if close is inside zone
            elif zone.bottom <= close <= zone.top:
                self._apply_bar_damage(zone, close)
                changed = zone.current_hp != old_hp

            if zone.current_hp <= 0:
                killed.append(zone_id)
                self._invalidated_zone_ids.add(zone_id)
            elif changed:
                health_updates.append((zone.health, zone_id))

        # Remove killed zones from active tracking
        for zone_id in killed:
            self._zones.pop(zone_id, None)

        # Persist to DB (skip in backtest mode)
        if not self._backtest_mode and self._db_pool:
            await self._persist(killed, health_updates)

        if killed:
            log_info(
                f"ZoneHealthTracker({self._ticker}): invalidated {len(killed)} zone(s): {killed}"
            )

        return killed

    def get_zone_health(self, zone_id: int) -> float | None:
        """Return current health ratio for a zone."""
        zone = self._zones.get(zone_id)
        if zone is None:
            if zone_id in self._invalidated_zone_ids:
                return 0.0
            return None
        return zone.health

    def get_health_map(self) -> dict[tuple[float, float], float]:
        """Return health map keyed by (top, bottom) for all tracked zones.

        Used by trade_service._create_trade() to enrich zones before KL TP.
        """
        return {(z.top, z.bottom): z.health for z in self._zones.values()}

    # ── Private helpers ───────────────────────────────────────────────

    def _compute_starting_hp(self, depth: float) -> float:
        """Compute starting HP for a zone based on its depth."""
        from ._level_tiers import distance_multiplier_for_ticker

        baseline = _ZONE_HEALTH_DEPTH_BASELINE * distance_multiplier_for_ticker(self._ticker)
        return min((depth / baseline) * 100, 200)

    def _apply_bar_damage(self, zone: ZoneState, close: float) -> None:
        """Apply damage from a single 5m bar close inside the zone."""
        dist_from_top = zone.top - close
        dist_from_bottom = close - zone.bottom
        penetration = min(dist_from_top, dist_from_bottom)
        damage = (penetration / zone.depth) * 100
        zone.current_hp = max(0.0, zone.current_hp - damage)

    def _check_fast_traversal(self, zone: ZoneState, close: float) -> bool:
        """Check if a 5m bar close is beyond the far edge + buffer.

        Supply: close > top + buffer (price pushed up through)
        Demand: close < bottom - buffer (price pushed down through)
        """
        buf = self._establishment_buffer
        if zone.direction in ("supply", "resistance"):
            return close > zone.top + buf
        else:  # demand, support
            return close < zone.bottom - buf

    async def _persist(
        self,
        killed: list[int],
        health_updates: list[tuple[float, int]],
    ) -> None:
        """Write health changes and invalidations to DB."""
        if not self._db_pool or (not killed and not health_updates):
            return

        try:
            from repositories.zones import ZoneRepository

            repo = ZoneRepository(self._db_pool)
            if health_updates:
                await repo.update_zone_health_batch(health_updates)
            if killed:
                await repo.kill_zones(killed)
        except Exception as e:  # noqa: BLE001 - DB write failure should not crash
            log_error(
                f"ZoneHealthTracker({self._ticker}): "
                f"DB persist failed (in-memory state retained): {e}"
            )


# ─────────────────────────────────────────────────────────────────────
# Zone Health Subscriber
# ─────────────────────────────────────────────────────────────────────


class ZoneHealthSubscriber:
    """Subscribes to PriceUpdatedEvent and delegates to per-ticker trackers.

    Backtest mode is auto-detected from the event (time_context presence).
    Workers use spawn, so module-level _trackers are naturally isolated.
    """

    def __init__(
        self,
        get_db_pool: Callable[[], asyncpg.Pool | None],
        *,
        establishment_buffer: float = _DEFAULT_ESTABLISHMENT_BUFFER,
    ):
        self._get_db_pool = get_db_pool
        self._establishment_buffer = establishment_buffer

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Handle price update — delegate to per-ticker tracker."""
        is_backtest = event.time_context is not None
        tracker = await self._get_or_create_tracker(event.ticker, backtest=is_backtest)
        if tracker is None:
            return

        invalidated = await tracker.on_price_tick(event.price, event.timestamp)

        # Broadcast zone invalidation to frontend (live mode only)
        if invalidated and not is_backtest:
            from services.broadcaster import send_to_frontend

            for zone_id in invalidated:
                await send_to_frontend(
                    "ZoneInvalidatedEvent",
                    {"zone_id": zone_id, "ticker": event.ticker},
                )

    async def _get_or_create_tracker(
        self, ticker: str, *, backtest: bool = False
    ) -> ZoneHealthTracker | None:
        """Get existing tracker or create + initialize a new one."""
        if ticker in _trackers:
            return _trackers[ticker]

        db_pool = self._get_db_pool() if self._get_db_pool is not None else None
        tracker = ZoneHealthTracker(
            db_pool=db_pool,
            ticker=ticker,
            backtest_mode=backtest,
            establishment_buffer=self._establishment_buffer,
        )
        await tracker.load_zones()
        _trackers[ticker] = tracker
        return tracker
