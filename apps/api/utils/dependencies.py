"""
FastAPI Dependencies

Provides dependency injection for routers to access shared state
like db_pool and trading_engine without circular imports.

Usage in routers:
    from utils.dependencies import get_trading_engine, get_db, get_repositories

    @router.get("/trades")
    async def get_trades(engine = Depends(get_trading_engine)):
        return await engine.get_open_trades()

    @router.get("/levels")
    async def get_levels(repos = Depends(get_repositories)):
        return await repos.levels.get_current_levels("SPX")
"""

from typing import Any, Optional, cast

from fastapi import Request

from domain.types import SystemConfigDict
from repositories import Repositories
from utils.exceptions import ServiceUnavailableError

# --- Required Dependencies (raise 503 if not available) ---


async def get_trading_engine(request: Request) -> Any:
    """Dependency that provides the trading engine."""
    engine = getattr(request.app.state, "trading_engine", None)
    if not engine:
        raise ServiceUnavailableError(
            "Trading engine not initialized", code="TRADING_ENGINE_UNAVAILABLE"
        )
    return engine


async def get_db(request: Request) -> Any:
    """Dependency that provides the database pool."""
    pool = getattr(request.app.state, "db_pool", None)
    if not pool:
        raise ServiceUnavailableError("Database not connected", code="DATABASE_UNAVAILABLE")
    return pool


# --- Optional Dependencies (return None if not available) ---


async def get_trading_engine_optional(request: Request) -> Optional[Any]:
    """Dependency that provides the trading engine, or None if not initialized."""
    return getattr(request.app.state, "trading_engine", None)


async def get_db_optional(request: Request) -> Optional[Any]:
    """Dependency that provides the database pool, or None if not connected."""
    return getattr(request.app.state, "db_pool", None)


def get_config(request: Request) -> SystemConfigDict:
    """Dependency that provides the config dict."""
    # Cast needed: getattr returns Any, but app.state.config is SystemConfigDict
    return cast(SystemConfigDict, getattr(request.app.state, "config", {}))


def get_tts(request: Request) -> Optional[Any]:
    """Dependency that provides the Kokoro TTS instance (may be None)."""
    return getattr(request.app.state, "kokoro_tts", None)


def get_schwab_clients(request: Request) -> dict[str, Any]:
    """Dependency that provides the Schwab clients dict."""
    return getattr(request.app.state, "schwab_clients", {})


def get_price_cache(request: Request) -> dict[str, Any]:
    """Dependency that provides the price cache."""
    return getattr(request.app.state, "price_cache", {})


# --- Repository Dependencies ---


async def get_repositories(request: Request) -> Repositories:
    """
    Dependency that provides the Repositories container.
    Creates repositories with the database pool.
    """
    pool = getattr(request.app.state, "db_pool", None)
    if not pool:
        raise ServiceUnavailableError("Database not connected", code="DATABASE_UNAVAILABLE")
    return Repositories.create(pool)


async def get_repositories_optional(request: Request) -> Optional[Repositories]:
    """
    Dependency that provides the Repositories container, or None if DB not connected.
    Useful for status endpoints that should work even when DB is down.
    """
    pool = getattr(request.app.state, "db_pool", None)
    if not pool:
        return None
    return Repositories.create(pool)
