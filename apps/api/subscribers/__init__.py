"""
Event Subscribers

Handlers that subscribe to events from the EventBus.
Event names ALWAYS match the class name exactly.

Subscribers:
- PriceUpdatedEvent: WebSocket broadcast, trade monitoring, positions snapshot
- Trade lifecycle events: WebSocket broadcast, TTS announcements
- TradeAlertQualifiedEvent/TradeAlertDisqualifiedEvent: Frontend notifications
- MarketConditionsChangedEvent: Dashboard updates
- ProfileConfigChangedEvent: Config reload, TTS
- GapDetectedEvent, ErrorRaisedEvent, TradeConfirmationRequiredEvent: Frontend notifications

Usage:
    from subscribers import register_subscribers

    register_subscribers(event_bus, get_trading_engine, get_db_pool, get_kokoro_tts)
"""

from .price_subscriber import (
    # Price handlers
    PriceUpdatedSubscriber,
    TradeMonitoringSubscriber,
    PositionsSnapshotSubscriber,
    # Trade lifecycle handlers
    TradePendingSubscriber,
    TradeTriggeredSubscriber,
    TradeOpenedSubscriber,
    TradeClosedSubscriber,
    TradeSettingsChangedSubscriber,
    # Alert handlers
    TradeAlertQualifiedSubscriber,
    TradeAlertDisqualifiedSubscriber,
    # Config handlers
    ProfileConfigChangedSubscriber,
    # Market handlers
    MarketConditionsChangedSubscriber,
    GapDetectedSubscriber,
    # Error handlers
    ErrorRaisedSubscriber,
    # Confirmation handlers
    TradeConfirmationRequiredSubscriber,
    # Registration
    register_subscribers,
    register_price_subscribers,  # Backward compatibility alias
)

__all__ = [
    # Price handlers
    "PriceUpdatedSubscriber",
    "TradeMonitoringSubscriber",
    "PositionsSnapshotSubscriber",
    # Trade lifecycle handlers
    "TradePendingSubscriber",
    "TradeTriggeredSubscriber",
    "TradeOpenedSubscriber",
    "TradeClosedSubscriber",
    "TradeSettingsChangedSubscriber",
    # Alert handlers
    "TradeAlertQualifiedSubscriber",
    "TradeAlertDisqualifiedSubscriber",
    # Config handlers
    "ProfileConfigChangedSubscriber",
    # Market handlers
    "MarketConditionsChangedSubscriber",
    "GapDetectedSubscriber",
    # Error handlers
    "ErrorRaisedSubscriber",
    # Confirmation handlers
    "TradeConfirmationRequiredSubscriber",
    # Registration
    "register_subscribers",
    "register_price_subscribers",
]
