"""
API Routers

This package contains FastAPI routers extracted from main.py for better organization.

Current routers:
- settings: Runtime settings (require-approval toggle)
- trading: Trade CRUD operations, manual trades, close operations
- alerts: Alert queries and indicator versions
- signals: Skipped signals
- levels: Key levels (static and dynamic price levels)
- zones: FVG zones
- gaps: Open and Gap data
- conditions: Market conditions
- options: Option quotes
- accounts: Trading accounts
- system: Status and health checks
- positions: Open/closed positions and P&L
- reports: Daily reports and EOD operations
- data: Data gaps and reset operations
- backtest: Backtesting operations
- simulation: Replay mode operations
- flowcharts: Signal qualification flowcharts
"""

from .settings import router as settings_router
from .trading import router as trading_router
from .alerts import router as alerts_router, signals_router
from .levels import router as levels_router
from .zones import router as zones_router
from .gaps import router as gaps_router
from .conditions import router as conditions_router
from .options import router as options_router
from .accounts import router as accounts_router
from .system import router as system_router
from .positions import router as positions_router
from .reports import router as reports_router
from .data import router as data_router
from .backtest import router as backtest_router
from .simulation import router as simulation_router
from .flowcharts import router as flowcharts_router

__all__ = [
    'settings_router',
    'trading_router',
    'alerts_router',
    'signals_router',
    'levels_router',
    'zones_router',
    'gaps_router',
    'conditions_router',
    'options_router',
    'accounts_router',
    'system_router',
    'positions_router',
    'reports_router',
    'data_router',
    'backtest_router',
    'simulation_router',
    'flowcharts_router',
]
