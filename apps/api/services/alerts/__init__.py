"""
Alert Service - Public API

Processes incoming alerts from TradingView webhooks.

Usage:
    from services.alerts import AlertService

    alert_service = AlertService(db_pool=db_pool)
    result = await alert_service.process_alert(raw_message)
"""

from .alert_service import AlertService, AlertResult

__all__ = ["AlertService", "AlertResult"]
