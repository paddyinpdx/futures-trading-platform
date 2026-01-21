"""
Trading Service - Public API

Manages trade lifecycle: qualification, entry, monitoring, exit.

Usage:
    from services.trading import TradeService

    trade_service = TradeService(repos=repos)
    await trade_service.open_trade(alert, profile)
    await trade_service.check_exits(ticker, price, levels)
"""

from .trade_service import TradeService

__all__ = ["TradeService"]
