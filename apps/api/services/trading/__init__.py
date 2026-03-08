"""
Trading Services - Public API

Two services with clear responsibilities:

TradeManagementService (TradeService):
    Manages trade lifecycle - open, close, pending orders.

TradeMonitoringService:
    Monitors open trades for exit conditions.

Usage:
    from services.trading import TradeService, TradeMonitoringService

    # Lifecycle operations
    trade_service = TradeService(db_pool, system_config)
    await trade_service.open_trade(alert)
    await trade_service.close_trade(trade_id, price, reason)

    # Exit monitoring
    monitoring = TradeMonitoringService(db_pool, system_config)
    result = await monitoring.check_exits(ticker, price)
"""

from .trade_service import TradeService
from .trade_monitoring_service import TradeMonitoringService
from ._exit_orchestration import TradeMonitoringResult, TradeExitDecision
from ._entry_logic import compute_fvgrev_entry, FVGRevEntryResult

# Alias for future rename
TradeManagementService = TradeService

__all__ = [
    "TradeService",
    "TradeManagementService",
    "TradeMonitoringService",
    "TradeMonitoringResult",
    "TradeExitDecision",
    "compute_fvgrev_entry",
    "FVGRevEntryResult",
]
