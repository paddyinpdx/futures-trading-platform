"""
Shared test fixtures for Keryx API tests.

This module provides:
- Async HTTP client for API endpoint testing (hits running server)
- Database fixtures for integration tests
- Mock fixtures for unit tests

IMPORTANT: These tests require the API server to be running.
Start the server with: docker-compose up
"""

import os
import pytest
import asyncio
import asyncpg
from unittest.mock import AsyncMock, MagicMock
from decimal import Decimal
from uuid import uuid4
from datetime import datetime

from httpx import AsyncClient


# ============= Configuration =============

# API base URL - defaults to local Docker setup
API_BASE_URL = os.environ.get("KERYX_API_URL", "http://localhost:8000")


# ============= Event Loop =============


@pytest.fixture(scope="session")
def event_loop():
    """Create event loop for async tests."""
    policy = asyncio.get_event_loop_policy()
    loop = policy.new_event_loop()
    yield loop
    loop.close()


# ============= HTTP Client Fixture =============


@pytest.fixture
async def client():
    """
    Async HTTP client for testing API endpoints.

    Connects to the running API server (not in-process).
    Requires the API to be running via docker-compose.

    Usage:
        async def test_example(client):
            response = await client.get("/api/levels/current")
            assert response.status_code == 200
    """
    async with AsyncClient(base_url=API_BASE_URL, timeout=30.0) as client:
        yield client


# ============= Mock Fixtures (for unit tests) =============


@pytest.fixture
def mock_db():
    """Mock database pool for unit tests."""
    db = AsyncMock(spec=asyncpg.Pool)
    db.fetch = AsyncMock(return_value=[])
    db.fetchrow = AsyncMock(return_value=None)
    db.fetchval = AsyncMock(return_value=None)
    db.execute = AsyncMock()
    return db


@pytest.fixture
def mock_trading_engine():
    """Mock trading engine for unit tests."""
    engine = MagicMock()
    engine.is_trading_enabled = MagicMock(return_value=True)
    engine.is_market_hours = MagicMock(return_value=True)
    engine.get_open_trades = AsyncMock(return_value=[])
    engine.config = {"trading": {"enabled": True}}
    return engine


# ============= Sample Data Fixtures =============


@pytest.fixture
def sample_trade():
    """Sample trade record for testing."""
    return {
        "id": uuid4(),
        "alert_id": uuid4(),
        "ticker": "SPX",
        "schwab_account": "Demo",
        "direction": "bullish",
        "option_type": "call",
        "strike": Decimal("6000"),
        "entry_price": Decimal("5995"),
        "entry_option_price": Decimal("2.50"),
        "entry_delta": Decimal("0.50"),
        "profit_target_pct": Decimal("100"),
        "stop_loss_pct": Decimal("50"),
        "status": "open",
        "opened_at": datetime.now(),
        "management_mode": "scalper",
        "peak_pnl_pct": Decimal("0"),
        "max_drawdown_pct": Decimal("0"),
        "breakeven_triggered": False,
        "price_source": "simulated",
    }


@pytest.fixture
def sample_alert():
    """Sample trade alert for testing."""
    return {
        "id": uuid4(),
        "ticker": "SPX",
        "source": "REV",
        "direction": "bullish",
        "confidence": 75,
        "price": Decimal("5995.50"),
        "message": "REV|SPX|bullish|Pin Bar (75%)|5995.50",
        "traded": False,
        "created_at": datetime.now(),
    }


@pytest.fixture
def sample_level():
    """Sample level record for testing."""
    return {
        "name": "PrevHigh",
        "display_name": "Previous Day High",
        "price": Decimal("6050.25"),
        "source": "KDL",
        "created_at": datetime.now(),
    }
