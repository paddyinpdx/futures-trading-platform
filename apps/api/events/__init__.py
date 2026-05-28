"""
Events Package - Pub/sub event system for decoupled component communication.

Naming convention: [Resource][PastTenseVerb]Event
The event class name IS the event name used everywhere:
    - publish("PriceUpdatedEvent", event)
    - subscribe("PriceUpdatedEvent", handler)
    - send_to_frontend("PriceUpdatedEvent", data)

Usage:
    from events import get_event_bus, PriceUpdatedEvent

    # Publish an event
    event_bus = get_event_bus()
    await event_bus.publish("PriceUpdatedEvent", PriceUpdatedEvent(...))

    # Subscribe to events (typically done in subscribers/price_subscriber.py)
    event_bus.subscribe("PriceUpdatedEvent", my_handler)
"""

# Re-export commonly used items for clean imports
from events.bus import EventBus, get_event_bus, init_event_bus


# Redis bus imports are lazy to avoid requiring redis package for tests
# Import these directly from events.redis_bus when needed:
#   from events.redis_bus import RedisEventBus, get_redis_bus, init_redis_bus, ...
def __getattr__(name: str) -> object:
    """Lazy import for Redis bus components."""
    redis_exports = {
        "RedisEventBus",
        "get_redis_bus",
        "init_redis_bus",
        "close_redis_bus",
        "STREAM_TRADE_ALERTS",
        "STREAM_LEVEL_ALERTS",
        "CONSUMER_GROUP_API",
    }
    if name in redis_exports:
        from events import redis_bus

        return getattr(redis_bus, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


from events.types import (
    # Price Events
    PriceUpdatedEvent,
    # Trade Lifecycle Events
    TradeCancelledEvent,
    TradeClosedEvent,
    TradeClosingEvent,
    TradeClosingRevertedEvent,
    TradeOpenedEvent,
    TradePendingApprovalEvent,
    TradePendingEvent,
    TradePartialCloseEvent,
    TradePromotedToOpenEvent,
    TradeTriggeredEvent,
    TradeSettingsChangedEvent,
    # Alert Events
    TradeAlertStoredEvent,
    TradeAlertQualifiedEvent,
    TradeAlertDisqualifiedEvent,
    # Config Events
    ProfileConfigChangedEvent,
    # Market Events
    LevelUpdatedEvent,
    GapDetectedEvent,
    GapFilledEvent,
    ZoneFilledEvent,
    FvgNewEvent,
)

__all__ = [
    # In-memory Bus
    "EventBus",
    "get_event_bus",
    "init_event_bus",
    # Redis Bus (lazy imports - require redis package)
    "RedisEventBus",
    "get_redis_bus",
    "init_redis_bus",
    "close_redis_bus",
    "STREAM_TRADE_ALERTS",
    "STREAM_LEVEL_ALERTS",
    "CONSUMER_GROUP_API",
    # Price Events
    "PriceUpdatedEvent",
    # Trade Lifecycle Events
    "TradePendingApprovalEvent",
    "TradePendingEvent",
    "TradeTriggeredEvent",
    "TradeOpenedEvent",
    "TradePromotedToOpenEvent",
    "TradeClosedEvent",
    "TradeClosingEvent",
    "TradeClosingRevertedEvent",
    "TradeCancelledEvent",
    "TradePartialCloseEvent",
    "TradeSettingsChangedEvent",
    # Alert Events
    "TradeAlertStoredEvent",
    "TradeAlertQualifiedEvent",
    "TradeAlertDisqualifiedEvent",
    # Config Events
    "ProfileConfigChangedEvent",
    # Market Events
    "LevelUpdatedEvent",
    "ZoneFilledEvent",
    "GapDetectedEvent",
    "GapFilledEvent",
    "FvgNewEvent",
]
