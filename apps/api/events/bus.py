"""
Event Bus - Simple pub/sub for application events.

Provides decoupled communication between components. Publishers emit events
without knowing who handles them. Subscribers receive events without knowing
who published them.

Naming convention: Event names ALWAYS match the class name exactly.
    - Class: PriceUpdatedEvent
    - Publish: publish("PriceUpdatedEvent", event)
    - Subscribe: subscribe("PriceUpdatedEvent", handler)

Usage:
    from events import get_event_bus, PriceUpdatedEvent

    # Subscribe to events
    event_bus = get_event_bus()
    event_bus.subscribe("PriceUpdatedEvent", handle_price_update)

    # Publish events
    await event_bus.publish("PriceUpdatedEvent", PriceUpdatedEvent(...))

Event Types:
    See events/types.py for all event dataclass definitions.

Subscribers:
    See subscribers/price_subscriber.py for all event handlers.

Redis Integration:
    The event bus can optionally publish events to Redis Pub/Sub for cross-process
    communication. This is useful when running multiple API instances or when the
    webhook service needs to broadcast events to the API.

    Events published to Redis:
    - PriceUpdatedEvent: Published to "events:prices:{ticker}" channel
    - UI events: Published to "events:ui" channel
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable
from datetime import datetime
from typing import TYPE_CHECKING, Callable, Optional, cast

import asyncpg

from domain.types import JsonValue
from utils.logger import log_debug, log_error

# Event handler type: Callable[..., Awaitable] is the only way to express
# "any async callable" since handlers take different event types (PriceUpdatedEvent,
# TradeOpenedEvent, etc.). Python's type system has no way to express this without Any.
_EventHandler = Callable[..., Awaitable[object]]  # type: ignore[explicit-any]  # Callable[...] requires Any params; no alternative for heterogeneous event handlers

if TYPE_CHECKING:
    from repositories.events import EventRepository

# Event types that should NOT be persisted (too frequent)
_SKIP_PERSISTENCE = {"PriceUpdatedEvent"}


# Event types that should be published to Redis Pub/Sub for cross-process communication
_REDIS_PUBSUB_EVENTS = {
    "PriceUpdatedEvent",  # Ephemeral price updates
}


class EventBus:
    """
    Simple async event bus for pub/sub communication.

    Thread-safe for async operations. Subscribers are called concurrently
    for each event. Events are persisted to the database for audit/debugging
    (except high-frequency events like PriceUpdatedEvent).

    Optionally publishes to Redis Pub/Sub for cross-process communication
    when Redis is available and configured.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, list[_EventHandler]] = {}
        self._db_pool: asyncpg.Pool | None = None
        self._event_repo: EventRepository | None = None
        self._redis_enabled = os.environ.get("REDIS_URL") is not None
        self._backtest_mode = False
        # Handlers that are skipped during backtest replay (WebSocket, TTS, etc.)
        self._skip_during_backtest_handlers: set[int] = set()
        # Pre-filtered handler dict for backtest fast path (built on mode switch)
        self._backtest_handlers: dict[str, list[_EventHandler]] = {}

    def set_db_pool(self, db_pool: asyncpg.Pool) -> None:
        """Set the database pool for event persistence."""
        from repositories.events import EventRepository

        self._db_pool = db_pool
        self._event_repo = EventRepository(db_pool)

    def _extract_event_timestamp(self, event: object) -> datetime | None:
        """
        Extract timestamp from event for database persistence.

        Priority:
        1. time_context.current_time (backtest mode - simulated time)
        2. event.timestamp (event's logical time)
        3. None (let database use NOW())

        This ensures backtest events are stored with historical timestamps,
        making event flow identical to live trading except for the time values.
        """
        # Check for historical context (backtest mode)
        if hasattr(event, "time_context") and event.time_context is not None:
            ctx = event.time_context
            if hasattr(ctx, "current_time") and ctx.current_time is not None:
                return cast(datetime, ctx.current_time)

        # Fall back to event's timestamp field
        if hasattr(event, "timestamp") and event.timestamp is not None:
            return cast(datetime, event.timestamp)

        # Let database use NOW()
        return None

    def set_backtest_mode(self, enabled: bool) -> None:
        """Enable/disable backtest fast path.

        When enabled, publish() skips serialization, DB persistence, Redis,
        and asyncio task creation — calling handlers directly and sequentially.
        Also pre-builds a filtered handler dict that excludes live-only handlers
        (WebSocket broadcasts, TTS, etc.) to avoid ~45k no-op calls per day.
        """
        self._backtest_mode = enabled
        if enabled:
            # Pre-build filtered handler list (excludes live-only handlers)
            self._backtest_handlers = {}
            for event_type, handlers in self._subscribers.items():
                filtered = [h for h in handlers if id(h) not in self._skip_during_backtest_handlers]
                if filtered:
                    self._backtest_handlers[event_type] = filtered
        else:
            self._backtest_handlers = {}

    def subscribe(
        self,
        event_type: str,
        handler: _EventHandler,
        *,
        skip_during_backtest: bool = False,
    ) -> None:
        """
        Subscribe to an event type.

        Args:
            event_type: Event class name (e.g., "PriceUpdatedEvent")
            handler: Async function to call when event is published.
                     Signature: async def handler(event_data) -> None
            skip_during_backtest: If True, handler is skipped during backtest mode.
                       Use for WebSocket broadcasts, TTS, and other UI-only handlers.
        """
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []
        self._subscribers[event_type].append(handler)
        if skip_during_backtest:
            self._skip_during_backtest_handlers.add(id(handler))
        log_debug(f"Subscribed {getattr(handler, '__name__', repr(handler))} to {event_type}")

    def unsubscribe(self, event_type: str, handler: _EventHandler) -> None:
        """Remove a handler from an event type."""
        if event_type in self._subscribers:
            self._subscribers[event_type] = [
                h for h in self._subscribers[event_type] if h != handler
            ]

    async def publish(self, event_type: str, data: object) -> None:
        """
        Publish an event to all subscribers.

        Events are also persisted to the database for audit/debugging
        (except high-frequency events like PriceUpdatedEvent).

        Args:
            event_type: Event class name (e.g., "PriceUpdatedEvent")
            data: Event instance (e.g., PriceUpdatedEvent(...))
        """
        # Backtest fast path: skip serialization, persistence, Redis, asyncio tasks.
        # Uses pre-filtered handler list that excludes live-only handlers.
        if self._backtest_mode:
            handlers = self._backtest_handlers.get(event_type, [])
            if not handlers:
                return
            for handler in handlers:
                await handler(data)
            return

        from utils.transformers import serialize_for_json

        handlers = self._subscribers.get(event_type, [])

        # Format payload for logging and persistence (serialize for JSON)
        raw_payload: object
        if hasattr(data, "__dict__"):
            raw_payload = {k: v for k, v in data.__dict__.items() if not k.startswith("_")}
        else:
            raw_payload = data

        # Serialize to JSON-compatible types (UUID, Decimal, datetime -> str/float)
        payload = serialize_for_json(raw_payload)

        # Extract timestamp for persistence (backtesting uses historical time)
        event_timestamp = self._extract_event_timestamp(data)

        # Log and persist all events except PriceUpdatedEvent (too frequent)
        # Bus logs at DEBUG — human-readable logs come from subscribers
        if event_type not in _SKIP_PERSISTENCE:
            log_debug(f"Event: {event_type} | {payload}")

            # Persist to database (fire and forget - don't block event delivery)
            if self._event_repo:
                asyncio.create_task(
                    self._event_repo.insert(event_type, payload, created_at=event_timestamp)
                )

        # Publish to Redis Pub/Sub for cross-process events (fire and forget)
        if self._redis_enabled and event_type in _REDIS_PUBSUB_EVENTS:
            asyncio.create_task(self._publish_to_redis(event_type, data, payload))

        if not handlers:
            return

        # Call all handlers concurrently
        tasks: list[asyncio.Task[object]] = []
        for handler in handlers:
            try:
                task: asyncio.Task[object] = asyncio.create_task(handler(data))  # type: ignore[arg-type]  # All handlers are async def (coroutines); Awaitable is the broadest we can type
                tasks.append(task)
            except Exception as e:  # noqa: BLE001 - event bus boundary
                log_error(
                    f"Error creating task for {getattr(handler, '__name__', repr(handler))}: {e}"
                )

        # Wait for all handlers to complete (with error handling)
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for i, result in enumerate(results):
                if isinstance(result, Exception):
                    handler_name = (
                        getattr(handlers[i], "__name__", repr(handlers[i]))
                        if i < len(handlers)
                        else "unknown"
                    )
                    log_error(f"Handler {handler_name} failed: {result}")

    async def _publish_to_redis(
        self, event_type: str, data: object, payload: dict[str, JsonValue]
    ) -> None:
        """
        Publish event to Redis Pub/Sub for cross-process communication.

        Args:
            event_type: Event class name
            data: Event instance
            payload: Serialized payload dict
        """
        try:
            from events.redis_bus import get_redis_bus

            redis_bus = get_redis_bus()
            if not redis_bus.is_connected:
                return

            # Determine channel based on event type
            if event_type == "PriceUpdatedEvent":
                # Use ticker-specific channel for price events
                ticker = getattr(data, "ticker", "unknown")
                channel = f"events:prices:{ticker}"
            else:
                # Generic UI events channel
                channel = "events:ui"

            await redis_bus.publish_pubsub(channel, payload)
        except Exception as e:  # noqa: BLE001 - Redis publish failure (non-critical)
            log_debug(f"Redis pub/sub publish failed (non-critical): {e}")

    async def subscribe_redis_channel(self, channel: str, event_type: str) -> None:
        """
        Subscribe to a Redis Pub/Sub channel and route messages to local handlers.

        This enables receiving events from other processes (e.g., webhook service).

        Args:
            channel: Redis channel pattern (e.g., "events:prices:*")
            event_type: Event type to route messages to
        """
        if not self._redis_enabled:
            return

        try:
            from events.redis_bus import get_redis_bus

            redis_bus = get_redis_bus()
            if not redis_bus.is_connected:
                return

            async def redis_handler(channel_name: str, data: dict[str, JsonValue]) -> None:
                """Route Redis message to local event handlers."""
                handlers = self._subscribers.get(event_type, [])
                for handler in handlers:
                    try:
                        await handler(data)
                    except Exception as e:  # noqa: BLE001 - event handler boundary
                        log_error(f"Redis event handler error: {e}")

            await redis_bus.subscribe_pubsub(channel, redis_handler)
            log_debug(f"Subscribed to Redis channel {channel} for {event_type}")
        except Exception as e:  # noqa: BLE001 - Redis subscribe failure
            log_error(f"Failed to subscribe to Redis channel {channel}: {e}")


# Global event bus instance
_event_bus: Optional[EventBus] = None


def get_event_bus() -> EventBus:
    """Get the global EventBus instance, creating if needed."""
    global _event_bus
    if _event_bus is None:
        _event_bus = EventBus()
    return _event_bus


def init_event_bus() -> EventBus:
    """Initialize the global EventBus instance."""
    global _event_bus
    _event_bus = EventBus()
    return _event_bus
