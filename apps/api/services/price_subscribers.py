"""
Price Event Subscribers - DEPRECATED LOCATION

This module has moved to subscribers.price_subscriber.
This file exists for backward compatibility during migration.

Usage (NEW):
    from subscribers import register_price_subscribers

Usage (OLD - deprecated):
    from services.price_subscribers import register_price_subscribers
"""

# Re-export from new location for backward compatibility
from subscribers.price_subscriber import (
    TradeAlertProcessingSubscriber,
    TradeMonitoringSubscriber,
    WebSocketBroadcastSubscriber,
    register_price_subscribers,
)

__all__ = [
    "TradeAlertProcessingSubscriber",
    "TradeMonitoringSubscriber",
    "WebSocketBroadcastSubscriber",
    "register_price_subscribers",
]
