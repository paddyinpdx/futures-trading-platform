"""
Shared test fixtures for Keryx API tests.

This module provides:
- Async HTTP client for API endpoint testing (hits running server)
- Database fixtures for integration tests
- Mock fixtures for unit tests

IMPORTANT: Tests MUST run against the TEST infrastructure, NOT production.

To run tests:
    1. Start test containers: docker-compose -f docker-compose.test.yml up -d
    2. Run tests: cd apps/api && python -m pytest tests/api/ -v
    3. Stop test containers: docker-compose -f docker-compose.test.yml down -v

Test infrastructure (docker-compose.test.yml):
    - API: localhost:8100 (NOT 8000)
    - Postgres: localhost:5441 (NOT 5440)
    - Database: keryx_test (NOT keryx)
    - No TTS, no broker credentials

NEVER run tests against production (port 8000/5440). Production data is sacrosanct.
"""

import asyncio
import json
import os
from datetime import date as _date
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import asyncpg
import pytest
from httpx import AsyncClient


def in_session_now(headroom_minutes: int = 60) -> datetime:
    """Return a UTC timestamp guaranteed to fall within the current trading session window.

    Use this in tests (instead of ``datetime.now(timezone.utc)``) when inserting
    trades or other rows that must appear in "today's" view via session-scoped
    queries. On weekend/holiday gaps when no session is active (e.g. Sat 3 PM PT
    through Sun 3 PM PT), ``session_range_utc(trading_date_for(now))`` returns
    a future window — wall-clock ``now()`` falls outside it and rows get filtered.

    ``headroom_minutes`` (default 60) shifts the returned timestamp earlier
    when the session is about to end, so callers adding ``returned + delta``
    for downstream timestamps keep both endpoints in the same session. The
    60-min default safely handles the typical test pattern of opening at
    ``now`` and closing 5-45 minutes later. Callers needing a larger
    extension should pass an explicit ``headroom_minutes``. For paired
    ``(opened_at, closed_at)`` see ``in_session_open_close()``.
    """
    from utils.time import now_pt, session_range_utc, trading_date_for

    now_utc = datetime.now(timezone.utc)
    start_utc, end_utc = session_range_utc(trading_date_for(now_pt()))
    safe_end = end_utc - timedelta(minutes=headroom_minutes)
    if start_utc <= now_utc < safe_end:
        return now_utc
    return start_utc + timedelta(minutes=1)


def in_session_open_close(duration_minutes: int) -> tuple[datetime, datetime]:
    """Return ``(opened_at, closed_at)`` UTC timestamps both in the current session.

    The pair is ``duration_minutes`` apart. Headroom is added so the close
    can't spill into the next session even when the test runs near today's
    15:00 PT boundary. Tests need only specify the duration once; the
    helper handles the boundary math.
    """
    opened_at = in_session_now(headroom_minutes=duration_minutes + 5)
    return opened_at, opened_at + timedelta(minutes=duration_minutes)


# ============= Configuration =============

# API base URL - defaults to TEST container (port 8100), NOT production (8000)
# Tests MUST run against docker-compose.test.yml infrastructure
API_BASE_URL = os.environ.get("KERYX_API_URL", "http://localhost:8100")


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


# ============= Sample Data Fixtures =============


@pytest.fixture
def sample_trade():
    """Sample trade record for testing.

    Post-migration 145: trades.price_source column is dropped; not included here.
    """
    return {
        "id": uuid4(),
        "trade_alert_qualification_id": uuid4(),
        "ticker": "MES",
        "trading_account": "Test",
        "direction": "long",
        "entry_price": Decimal("5995"),
        "exit_settings": {
            "stop_loss": {"price": 5980.0},
            "take_profit": {"remainder": {"enabled": True, "points": 55.0}},
        },
        "status": "open",
        "opened_at": datetime.now(),
        "peak_pnl_pts": Decimal("0"),
        "max_drawdown_pts": Decimal("0"),
        "tighter_stop_triggered": False,
    }


@pytest.fixture
def sample_alert():
    """Sample trade alert for testing."""
    return {
        "id": uuid4(),
        "ticker": "SPX",
        "source": "FVGREV",
        "direction": "bullish",
        "price": Decimal("5995.50"),
        "message": "FVGREV|SPX|bullish|5995.50|Demand zone reversal|5990|09:45|654321|1H|final|5",
        "created_at": datetime.now(),
    }


@pytest.fixture
def sample_level():
    """Sample level record for testing."""
    return {
        "name": "prior_rth_high",
        "display_name": "Prior RTH High",
        "price": Decimal("6050.25"),
        "source": "KDL",
        "created_at": datetime.now(),
    }


# ============= Database Fixtures =============

# Database connection settings - defaults to TEST database (port 5441), NOT production (5440)
# Tests MUST run against docker-compose.test.yml infrastructure
DB_HOST = os.environ.get("KERYX_DB_HOST", "localhost")
DB_PORT = int(os.environ.get("KERYX_DB_PORT", "5441"))  # TEST port, not 5440
DB_NAME = os.environ.get("KERYX_DB_NAME", "keryx_test")  # TEST database
DB_USER = os.environ.get("KERYX_DB_USER", "keryx")
DB_PASSWORD = os.environ.get("KERYX_DB_PASSWORD", "keryx_test")  # TEST password


@pytest.fixture(scope="session", autouse=True)
def verify_test_environment():
    """
    SAFETY CHECK: Verify we're connecting to test infrastructure, not production.

    This runs once at the start of the test session and fails fast if:
    - API is running on production port (8000 instead of 8100)
    - Database is production (keryx instead of keryx_test)

    This is a critical safeguard against accidentally running tests against production.
    """
    import httpx

    # Check API port
    if "8000" in API_BASE_URL and "8100" not in API_BASE_URL:
        pytest.fail(
            f"SAFETY VIOLATION: Tests configured to hit production API port!\n"
            f"API_BASE_URL={API_BASE_URL}\n"
            f"Tests MUST use port 8100 (test container), not 8000 (production)."
        )

    # Check database port and name
    if DB_PORT == 5440:
        pytest.fail(
            f"SAFETY VIOLATION: Tests configured to hit production database port!\n"
            f"DB_PORT={DB_PORT}\n"
            f"Tests MUST use port 5441 (test container), not 5440 (production)."
        )

    if DB_NAME != "keryx_test":
        pytest.fail(
            f"SAFETY VIOLATION: Tests configured to use production database!\n"
            f"DB_NAME={DB_NAME}\n"
            f"Tests MUST use 'keryx_test', not 'keryx'."
        )

    # Verify API is actually the test container by checking health
    try:
        response = httpx.get(f"{API_BASE_URL}/health", timeout=5.0)
        if response.status_code == 200:
            # API is running - good
            pass
    except httpx.RequestError:
        # API not running or timeout - tests will fail but that's fine
        pass


@pytest.fixture
async def db_pool():
    """
    Database connection pool for integration tests.

    Creates a pool per test to avoid event loop issues.
    Use for direct database operations in tests.
    """
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        min_size=1,
        max_size=3,
    )
    yield pool
    await pool.close()


@pytest.fixture
async def system_config(db_pool):
    """
    Load SystemConfig for integration tests.

    Uses constants + defaults (no YAML dependency).
    """
    from constants import MARKET_CLOSE, MARKET_OPEN, TIMEZONE_PT
    from schemas.system_config import SystemConfig

    return SystemConfig(
        timezone=TIMEZONE_PT,
        market_open=MARKET_OPEN,
        market_close=MARKET_CLOSE,
    )


# ============= Test Data Helpers =============


class TestDataHelper:
    """Helper class for managing test data in the database."""

    def __init__(self, pool):
        self.pool = pool
        self._created_trades = []
        self._created_alerts = []
        self._created_levels = []
        self._created_trade_exits = []
        self._created_backtest_runs = []

    async def create_trade(
        self,
        direction: str = "long",  # New schema uses long/short
        ticker: str = "MES",
        status: str = "open",
        entry_price: float = 5995.0,
        source: str = "FVGREV",
        exit_price: float | None = None,
        opened_at: datetime | None = None,
        closed_at: datetime | None = None,
        pnl_points: float | None = None,
        exit_reason: str = "price_stop",
        quantity: int = 1,
        peak_pnl_pts: float = 0.0,
        backtest_run_id: str | None = None,
        price_source: str = "test",
    ) -> str:
        """Create a test trade and return its ID.

        For closed trades, pass status="closed" with exit_price, closed_at,
        pnl_points, and exit_reason. A trade_exit record is created automatically.

        ``opened_at`` defaults to ``in_session_now()`` (not the DB ``NOW()``) so
        rows fall inside the active session window even on weekend/holiday gaps.
        """
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        # Normalize bias for trade_alerts (uses bullish/bearish semantically;
        # column renamed direction → bias in migration 145).
        alert_bias = "bullish" if direction == "long" else "bearish"

        # First create a minimal alert (traded is now computed via EXISTS on trades)
        await self.pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            ticker,
            source,
            alert_bias,
            Decimal(str(entry_price)),
            f"{source}|{ticker}|{alert_bias}|Test Signal|{entry_price}",
        )
        self._created_alerts.append(alert_id)

        # Create confidence record (trades link to alerts via confidence)
        await self.pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        # Create the trade (direction uses long/short)
        from uuid import UUID as _UUID

        bt_run_uuid: _UUID | None = _UUID(backtest_run_id) if backtest_run_id else None

        if opened_at is None:
            opened_at = in_session_now()

        # Post-migration 145: trades.quantity / price_source columns are
        # dropped. Size lives on initial_quantity / remaining_quantity; the
        # price_source distinction (live vs simulated vs backtest) is no
        # longer recorded on the trade row itself.
        _ = price_source
        await self.pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_price, exit_settings, status,
                peak_pnl_pts, max_drawdown_pts, tighter_stop_triggered,
                initial_quantity, remaining_quantity,
                opened_at, closed_at, pnl_points, backtest_run_id
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13, $14,
                COALESCE($15, now()), $16, $17, $18
            )
            """,
            trade_id,
            confidence_id,
            ticker,
            "Test",
            direction,
            Decimal(str(entry_price)),
            Decimal(str(exit_price)) if exit_price is not None else None,
            json.dumps(
                {
                    "stop_loss": {
                        "price": entry_price - 15.0 if direction == "long" else entry_price + 15.0
                    },
                    "take_profit": {"remainder": {"enabled": True, "points": 55.0}},
                }
            ),
            status,
            Decimal(str(peak_pnl_pts)),
            Decimal("0"),
            False,
            quantity,
            0 if status == "closed" else quantity,
            opened_at,
            closed_at,
            Decimal(str(pnl_points)) if pnl_points is not None else None,
            bt_run_uuid,
        )
        self._created_trades.append(trade_id)

        # For closed trades, create a trade_exit record (provides exit_reason)
        if status == "closed" and exit_price is not None:
            exit_id = uuid4()
            await self.pool.execute(
                """
                INSERT INTO trade_exits (id, trade_id, exit_sequence, quantity, exit_price,
                    exit_reason, pnl_points, closed_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                exit_id,
                trade_id,
                1,
                quantity,
                Decimal(str(exit_price)),
                exit_reason,
                Decimal(str(pnl_points or 0)),
                closed_at or datetime.now(),
            )
            self._created_trade_exits.append(exit_id)

        return str(trade_id)

    async def create_alert(
        self,
        direction: str = "bullish",
        ticker: str = "MES",
        price: float = 6000.0,
        source: str = "FVGREV",
    ) -> str:
        """Create a test alert and return its ID.

        Uses a fixed RTH timestamp so the alert is visible regardless of
        the allow_extended_hours profile setting (rth_only filter).
        """
        from datetime import datetime, timezone

        # Monday 10:00 AM PT = 18:00 UTC (within RTH 06:30-13:00 PT)
        rth_timestamp = datetime(2026, 1, 5, 18, 0, 0, tzinfo=timezone.utc)

        alert_id = uuid4()
        await self.pool.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            alert_id,
            rth_timestamp,
            ticker,
            source,
            direction,
            Decimal(str(price)),
            f"{source}|{ticker}|{direction}|Test Signal|{price}",
        )
        self._created_alerts.append(alert_id)

        # Also create a qualification record
        qualification_id = uuid4()
        await self.pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            qualification_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        return str(alert_id)

    async def insert_backtest_run(
        self,
        date_start: str,
        date_end: str | None = None,
        status: str = "completed",
        ticker: str = "MES",
    ) -> str:
        """Create a minimal backtest_runs row and return its ID.

        Creates a completed backtest run so effective-state logic picks it up.
        """
        run_id = uuid4()
        if date_end is None:
            date_end = date_start

        completed_at = datetime.now() if status == "completed" else None

        # asyncpg requires proper date objects, not strings
        start_date = _date.fromisoformat(date_start)
        end_date = _date.fromisoformat(date_end)

        await self.pool.execute(
            """
            INSERT INTO backtest_runs (
                id, config_snapshot, date_range_start, date_range_end,
                ticker, status, completed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            run_id,
            '{"qualification": {"gates": {}}}',
            start_date,
            end_date,
            ticker,
            status,
            completed_at,
        )
        self._created_backtest_runs.append(run_id)
        return str(run_id)

    async def get_trades_for_run(self, run_id: str) -> list[dict]:
        """
        Get all trades associated with a backtest run.

        For integration tests that need to verify backtest results.
        This replaces the removed /backtest/runs/{run_id}/trades endpoint.
        """
        rows = await self.pool.fetch(
            """
            SELECT id, ticker, direction, entry_price, exit_price,
                   pnl_points, status, backtest_run_id, initial_quantity
            FROM keryx_trades
            WHERE backtest_run_id = $1::uuid
            ORDER BY opened_at
            """,
            run_id,
        )
        return [dict(row) for row in rows]

    async def cleanup(self):
        """Remove all test data created by this helper."""
        # Delete trade_exits first (foreign key to trades)
        if self._created_trade_exits:
            await self.pool.execute(
                "DELETE FROM trade_exits WHERE id = ANY($1::uuid[])",
                self._created_trade_exits,
            )
            self._created_trade_exits = []

        # Delete trades (foreign key to trade_alert_qualifications)
        if self._created_trades:
            await self.pool.execute(
                "DELETE FROM keryx_trades WHERE id = ANY($1::uuid[])",
                self._created_trades,
            )
            self._created_trades = []

        # Delete alerts
        if self._created_alerts:
            await self.pool.execute(
                "DELETE FROM trade_alerts WHERE id = ANY($1::uuid[])",
                self._created_alerts,
            )
            self._created_alerts = []

        # Delete backtest runs
        if self._created_backtest_runs:
            await self.pool.execute(
                "DELETE FROM backtest_runs WHERE id = ANY($1::uuid[])",
                self._created_backtest_runs,
            )
            self._created_backtest_runs = []

        # Delete levels
        if self._created_levels:
            await self.pool.execute(
                "DELETE FROM levels WHERE id = ANY($1::uuid[])",
                self._created_levels,
            )
            self._created_levels = []


@pytest.fixture
async def test_data(db_pool):
    """
    Fixture that provides a TestDataHelper for creating and cleaning up test data.

    Usage:
        async def test_something(client, test_data):
            trade_id = await test_data.create_trade(direction="long")
            # ... test code ...
            # Cleanup happens automatically
    """
    helper = TestDataHelper(db_pool)
    yield helper
    await helper.cleanup()


@pytest.fixture
async def test_trade(db_pool, test_data):
    """
    Fixture that creates a single test trade and returns its ID.

    Cleanup is automatic via test_data fixture.
    """
    trade_id = await test_data.create_trade()
    return trade_id


@pytest.fixture
async def test_alert(db_pool, test_data):
    """
    Fixture that creates a single test alert and returns its ID.

    Cleanup is automatic via test_data fixture.
    """
    alert_id = await test_data.create_alert()
    return alert_id
