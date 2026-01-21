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
"""

import asyncio
from typing import Any, Callable, Dict, List, Optional

from utils.logger import log_debug, log_error

# Event types that should NOT be persisted (too frequent)
_SKIP_PERSISTENCE = {"PriceUpdatedEvent"}


class EventBus:
    """
    Simple async event bus for pub/sub communication.

    Thread-safe for async operations. Subscribers are called concurrently
    for each event. Events are persisted to the database for audit/debugging
    (except high-frequency events like PriceUpdatedEvent).
    """

    def __init__(self):
        self._subscribers: Dict[str, List[Callable]] = {}
        self._db_pool = None
        self._event_repo = None

    def set_db_pool(self, db_pool) -> None:
        """Set the database pool for event persistence."""
        from repositories.events import EventRepository

        self._db_pool = db_pool
        self._event_repo = EventRepository(db_pool)

    def _extract_event_timestamp(self, event: Any) -> Any:
        """
        Extract timestamp from event for database persistence.

        Priority:
        1. historical_context.current_time (backtest mode - simulated time)
        2. event.timestamp (event's logical time)
        3. None (let database use NOW())

        This ensures backtest events are stored with historical timestamps,
        making event flow identical to live trading except for the time values.
        """
        # Check for historical context (backtest mode)
        if hasattr(event, "historical_context") and event.historical_context is not None:
            ctx = event.historical_context
            if hasattr(ctx, "current_time") and ctx.current_time is not None:
                return ctx.current_time

        # Fall back to event's timestamp field
        if hasattr(event, "timestamp") and event.timestamp is not None:
            return event.timestamp

        # Let database use NOW()
        return None

    def subscribe(self, event_type: str, handler: Callable) -> None:
        """
        Subscribe to an event type.

        Args:
            event_type: Event class name (e.g., "PriceUpdatedEvent")
            handler: Async function to call when event is published.
                     Signature: async def handler(event_data: Any) -> None
        """
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []
        self._subscribers[event_type].append(handler)
        log_debug(f"Subscribed {handler.__name__} to {event_type}")

    def unsubscribe(self, event_type: str, handler: Callable) -> None:
        """Remove a handler from an event type."""
        if event_type in self._subscribers:
            self._subscribers[event_type] = [
                h for h in self._subscribers[event_type] if h != handler
            ]

    async def publish(self, event_type: str, data: Any) -> None:
        """
        Publish an event to all subscribers.

        Events are also persisted to the database for audit/debugging
        (except high-frequency events like PriceUpdatedEvent).

        Args:
            event_type: Event class name (e.g., "PriceUpdatedEvent")
            data: Event instance (e.g., PriceUpdatedEvent(...))
        """
        from utils.transformers import serialize_for_json

        handlers = self._subscribers.get(event_type, [])

        # Format payload for logging and persistence (serialize for JSON)
        if hasattr(data, "__dict__"):
            raw_payload = {k: v for k, v in data.__dict__.items() if not k.startswith("_")}
        else:
            raw_payload = data

        # Serialize to JSON-compatible types (UUID, Decimal, datetime -> str/float)
        payload = serialize_for_json(raw_payload)

        # Extract timestamp for persistence (backtesting uses historical time)
        event_timestamp = self._extract_event_timestamp(data)

        # Log and persist all events except PriceUpdatedEvent (too frequent)
        if event_type not in _SKIP_PERSISTENCE:
            from utils.logger import log_info

            log_info(f"Event: {event_type} | {payload}", "📡")

            # Persist to database (fire and forget - don't block event delivery)
            if self._event_repo:
                asyncio.create_task(
                    self._event_repo.insert(event_type, payload, created_at=event_timestamp)
                )

        if not handlers:
            return

        # Call all handlers concurrently
        tasks = []
        for handler in handlers:
            try:
                task = asyncio.create_task(handler(data))
                tasks.append(task)
            except Exception as e:
                log_error(f"Error creating task for {handler.__name__}: {e}")

        # Wait for all handlers to complete (with error handling)
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for i, result in enumerate(results):
                if isinstance(result, Exception):
                    handler_name = handlers[i].__name__ if i < len(handlers) else "unknown"
                    log_error(f"Handler {handler_name} failed: {result}")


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
