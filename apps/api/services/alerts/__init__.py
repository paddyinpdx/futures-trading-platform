"""
Alert Services - Public API for alert processing.

Two distinct services handle different alert types:

1. TradeAlertService - TRADE alerts (FVGREV, BBREV, PWR, etc.)
   Actionable alerts that may trigger trades → trade_alerts table

2. ContextAlertService - CONTEXT alerts (KDL, MPL, MA, RVW, 2DVW, FVG, COND, PRICE)
   Market context data used for trade qualification → levels, zones, conditions, gaps tables

Plain-text (sourceless) TV alerts are announced via the manual-alert TTS path in
handle_trade_alert; an unrecognized non-empty source is logged and dropped. (The old
LevelProximityAlertService / level_alerts store was removed.)

Usage:
    from services.alerts import TradeAlertService

    alert_service = TradeAlertService(db_pool=db_pool)
    alert_id = await alert_service.store_trade_alert(alert_data)
"""

from .trade_alert_service import TradeAlertService, AlertResult
from .context_alert_service import ContextAlertService

__all__ = [
    "TradeAlertService",
    "ContextAlertService",
    "AlertResult",
]
