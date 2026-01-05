"""
Services Layer

Provides business logic services that orchestrate between repositories,
external APIs, and domain logic. Services are stateless and receive
dependencies via constructor injection.

Usage:
    from services import OptionPricingService, TradeExecutionService

    pricing = OptionPricingService(db_pool, schwab_clients)
    quote = await pricing.get_atm_quote(underlying, direction)
"""

from .alert_processing import TradeAlertProcessingService
from .option_pricing import OptionPricingService
from .reporting import ReportingService
from .trade_monitoring import TradeMonitoringService

__all__ = [
    "TradeAlertProcessingService",
    "OptionPricingService",
    "ReportingService",
    "TradeMonitoringService",
]
