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
from .types import (
    TradeRow,
    TradeCreateInput,
    TradeCloseInput,
    TradeUpdateInput,
    PendingTradeUpdateInput,
    TradeAlertRow,
    TradeAlertQualificationRow,
    TradeAlertWithQualification,
    LevelRow,
    LevelDict,
    ZoneRow,
    PriceRow,
    PriceDict,
    BacktestRunRow,
    ErrorPayload,
    EventRow,
    SystemConfigDict,
    ExitSettingsDict,
    TokensDict,
    QuoteDict,
)

__all__ = [
    # Domain classes
    "Trade",
    "TradeAlert",
    # TypedDicts - Trades
    "TradeRow",
    "TradeCreateInput",
    "TradeCloseInput",
    "TradeUpdateInput",
    "PendingTradeUpdateInput",
    # TypedDicts - Trade Alerts
    "TradeAlertRow",
    "TradeAlertQualificationRow",
    "TradeAlertWithQualification",
    # TypedDicts - Levels/Zones
    "LevelRow",
    "LevelDict",
    "ZoneRow",
    # TypedDicts - Prices
    "PriceRow",
    "PriceDict",
    # TypedDicts - Backtest
    "BacktestRunRow",
    # TypedDicts - Events/Errors
    "ErrorPayload",
    "EventRow",
    # TypedDicts - Config
    "SystemConfigDict",
    "ExitSettingsDict",
    # TypedDicts - Broker
    "TokensDict",
    "QuoteDict",
]
