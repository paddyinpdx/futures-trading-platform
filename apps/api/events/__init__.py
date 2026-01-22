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
from events.types import (
    # Price Events
    PriceUpdatedEvent,
    # Trade Lifecycle Events
    TradeClosedEvent,
    TradeOpenedEvent,
    TradePendingEvent,
    TradeTriggeredEvent,
    TradeSettingsChangedEvent,
    # Alert Events
    TradeAlertStoredEvent,
    TradeAlertQualifiedEvent,
    TradeAlertDisqualifiedEvent,
    # Config Events
    ProfileConfigChangedEvent,
    # Market Events
    GapDetectedEvent,
    GapFilledEvent,
    MarketConditionsChangedEvent,
    ZoneFilledEvent,
    # Error Events
    ErrorRaisedEvent,
    # Confirmation Events
    TradeConfirmationRequiredEvent,
)

__all__ = [
    # Bus
    "EventBus",
    "get_event_bus",
    "init_event_bus",
    # Price Events
    "PriceUpdatedEvent",
    # Trade Lifecycle Events
    "TradePendingEvent",
    "TradeTriggeredEvent",
    "TradeOpenedEvent",
    "TradeClosedEvent",
    "TradeSettingsChangedEvent",
    # Alert Events
    "TradeAlertStoredEvent",
    "TradeAlertQualifiedEvent",
    "TradeAlertDisqualifiedEvent",
    # Config Events
    "ProfileConfigChangedEvent",
    # Market Events
    "MarketConditionsChangedEvent",
    "ZoneFilledEvent",
    "GapDetectedEvent",
    "GapFilledEvent",
    # Error Events
    "ErrorRaisedEvent",
    # Confirmation Events
    "TradeConfirmationRequiredEvent",
]
