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

from .option_pricing import OptionPricingService
from .reporting import ReportingService

__all__ = [
    "OptionPricingService",
    "ReportingService",
]
