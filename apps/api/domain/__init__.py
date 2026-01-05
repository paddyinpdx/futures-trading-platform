"""
Domain Layer

Provides type-safe domain models for core business entities.
These models replace raw dicts with typed dataclasses that provide:
- Type safety and IDE support
- Helper properties for common operations
- Validation and conversion methods

Usage:
    from domain import Trade, TradeAlert

    # Create from database row
    trade = Trade.from_dict(row)

    # Use typed properties
    if trade.is_open and trade.is_bullish:
        print(f"Open bullish trade: {trade.ticker}")

    # Convert to API response
    return trade.to_dict()
"""

from .trade import Trade
from .trade_alert import TradeAlert

__all__ = [
    "Trade",
    "TradeAlert",
]
