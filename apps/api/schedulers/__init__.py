"""
Background Schedulers

This package contains background task schedulers for the trading platform.

Note: Price polling is now built into PriceService.start_polling().
Trade monitoring is event-driven (triggered by price updates).
"""

from .announcements import announcement_scheduler

__all__ = [
    "announcement_scheduler",
]
