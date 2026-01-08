"""
Background Schedulers

This package contains background task schedulers for the trading platform.

Note: Trade monitoring is now event-driven (triggered by PRICE alerts).
The old trade_monitor_scheduler was removed in favor of calling
TradeMonitoringService directly from the alert handler.
"""

from .announcements import announcement_scheduler, time_decay_warning_scheduler
from .auth import schwab_auth_monitor
from .option_quotes import option_quotes_scheduler
from .positions import positions_update_scheduler
from .prices import price_polling_scheduler

__all__ = [
    "option_quotes_scheduler",
    "price_polling_scheduler",
    "positions_update_scheduler",
    "announcement_scheduler",
    "time_decay_warning_scheduler",
    "schwab_auth_monitor",
]
