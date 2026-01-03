"""
API Routers

This package contains FastAPI routers extracted from main.py for better organization.

Current routers:
- settings: Runtime settings (require-approval toggle)
- trading: Trade CRUD operations
- alerts: Alert queries and indicator versions
- signals: Skipped signals
- levels: Key levels and zones
- conditions: Market conditions
- options: Option quotes
- accounts: Trading accounts
- system: Status and health checks
- positions: Open/closed positions and P&L

Remaining endpoints to extract (see plans/api-refactor-phase2.md):
- 8 trading endpoints with TTS/broadcast_positions_snapshot dependencies
- Simulation endpoints (~3)
- Flowchart endpoints (2)
"""

from .settings import router as settings_router
from .trading import router as trading_router
from .alerts import router as alerts_router, signals_router
from .levels import router as levels_router
from .conditions import router as conditions_router
from .options import router as options_router
from .accounts import router as accounts_router
from .system import router as system_router
from .positions import router as positions_router

__all__ = [
    'settings_router',
    'trading_router',
    'alerts_router',
    'signals_router',
    'levels_router',
    'conditions_router',
    'options_router',
    'accounts_router',
    'system_router',
    'positions_router',
]
