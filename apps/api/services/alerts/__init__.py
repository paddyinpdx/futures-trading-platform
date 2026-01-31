"""
Alert Services - Public API for alert processing.

Three distinct services handle different alert types:

1. TradeAlertService - TRADE alerts (REV, REVM, MAC, ORB, FVGREV)
   Actionable alerts that may trigger trades → trade_alerts table

2. ContextAlertService - CONTEXT alerts (KDL, MPL, MA, RVW, DVW, FVG, COND, CAG, PRICE)
   Market context data used for trade qualification → levels, zones, conditions, gaps tables

3. LevelProximityAlertService - PROXIMITY alerts (unknown sources)
   Informational proximity notifications → level_alerts table

Usage:
    from services.alerts import TradeAlertService

    alert_service = TradeAlertService(db_pool=db_pool)
    alert_id = await alert_service.store_trade_alert(alert_data)
"""

from .trade_alert_service import TradeAlertService, AlertResult
from .context_alert_service import ContextAlertService
from .level_proximity_alert_service import LevelProximityAlertService

# Backwards compatibility alias (will be removed in future)
AlertService = TradeAlertService

__all__ = [
    "TradeAlertService",
    "ContextAlertService",
    "LevelProximityAlertService",
    "AlertService",  # Deprecated alias
    "AlertResult",
]
