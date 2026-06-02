"""
Unit Test Fixtures with Testcontainers

Provides a real PostgreSQL database for unit tests using testcontainers.
Each test runs in a transaction that gets rolled back for isolation.

Schema is loaded from db/init.sql + db/migrations/ to match production.
"""

from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import asyncpg
import pytest
from testcontainers.postgres import PostgresContainer

from constants.market import PT_TZ, TIMEZONE_PT
from schemas.trading_profiles import (
    ExitSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
    StopLossSettings,
)


def get_db_path():
    """Get the path to the db directory."""
    # Navigate from apps/api/tests/unit/ to db/
    current_dir = Path(__file__).parent
    return current_dir.parent.parent.parent.parent / "db"


def strip_psql_commands(sql: str) -> str:
    """Remove psql meta-commands and ownership statements from SQL.

    Testcontainers use a different database user, so we need to strip:
    - Lines starting with backslash (psql commands like \\restrict, \\connect)
    - ALTER ... OWNER TO statements
    - COMMENT ON statements (not essential for tests)
    """

    lines = sql.split("\n")
    filtered_lines = []
    for line in lines:
        stripped = line.strip()
        # Skip psql meta-commands
        if stripped.startswith("\\"):
            continue
        # Skip OWNER TO statements
        if "OWNER TO" in stripped:
            continue
        # Skip COMMENT ON statements (not essential for tests)
        if stripped.startswith("COMMENT ON"):
            continue
        filtered_lines.append(line)

    return "\n".join(filtered_lines)


def load_init_sql():
    """Load init.sql which is the base schema.

    init.sql is periodically reset to match schema.sql (current production state).
    Migrations in db/migrations/ are applied on top of init.sql.
    """
    db_path = get_db_path()
    init_sql_path = db_path / "init.sql"

    if not init_sql_path.exists():
        raise FileNotFoundError(f"init.sql not found at {init_sql_path}")

    with open(init_sql_path, "r") as f:
        return strip_psql_commands(f.read())


def load_migrations():
    """Load migration files from db/migrations/ in sorted order.

    Returns a list of (filename, sql_content) tuples.
    Skips archived migrations in subdirectories.
    """
    db_path = get_db_path()
    migrations_path = db_path / "migrations"

    if not migrations_path.exists():
        return []

    migrations = []
    # Only get .sql files directly in migrations/, not in subdirectories
    for migration_file in sorted(migrations_path.glob("*.sql")):
        if migration_file.is_file():
            with open(migration_file, "r") as f:
                sql = strip_psql_commands(f.read())
                migrations.append((migration_file.name, sql))

    return migrations


def load_seed_data_sql():
    """Load seed data for realistic test data.

    Seed data is extracted from production and provides realistic data
    structures for testing API responses.
    """
    current_dir = Path(__file__).parent
    seed_path = current_dir.parent / "fixtures" / "seed_data.sql"

    if not seed_path.exists():
        return None  # Seed data is optional

    with open(seed_path, "r") as f:
        return f.read()


def init_database_sync(host, port, user, password, database):
    """Initialize the database schema synchronously.

    Loads init.sql first, then applies all migrations from db/migrations/.
    This mirrors production: same migration path, same final schema.

    Note: Seed data is NOT loaded for unit tests. Unit tests create their own
    isolated data using transactions that roll back after each test.

    Seed data is loaded for API tests via docker-compose.test.yml, where the
    full HTTP layer and Pydantic validation need realistic data to validate against.
    """
    import psycopg2

    conn = psycopg2.connect(host=host, port=port, user=user, password=password, database=database)
    conn.autocommit = True
    cursor = conn.cursor()

    # Load and execute init.sql (base schema)
    init_sql = load_init_sql()
    cursor.execute(init_sql)

    # Apply migrations in order
    migrations = load_migrations()
    for _filename, sql in migrations:
        cursor.execute(sql)

    cursor.close()
    conn.close()


@pytest.fixture(scope="session")
def postgres_container():
    """
    Start a PostgreSQL container for the test session.
    The container is shared across all tests for speed.
    """
    with PostgresContainer("postgres:16") as postgres:
        # Initialize schema synchronously
        host = postgres.get_container_host_ip()
        port = postgres.get_exposed_port(5432)
        init_database_sync(host, port, postgres.username, postgres.password, postgres.dbname)
        yield postgres


@pytest.fixture
async def db(postgres_container):
    """
    Provide a database connection wrapped in a transaction.
    The transaction is rolled back after each test for isolation.
    """
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)

    conn = await asyncpg.connect(
        host=host,
        port=int(port),
        user=postgres_container.username,
        password=postgres_container.password,
        database=postgres_container.dbname,
    )

    # Start a transaction
    transaction = conn.transaction()
    await transaction.start()

    try:
        yield conn
    finally:
        # Roll back to isolate tests
        await transaction.rollback()
        await conn.close()


@pytest.fixture
async def unit_db_pool(postgres_container):
    """Provide an asyncpg.Pool against the testcontainer (separate from `db`).

    Use this when a service requires a pool (e.g., TradeService — TradeLogger's
    internal repo uses pool.acquire()). Tests using this fixture must clean up
    their own data; there is no transaction-rollback mechanism on a pool.
    Named `unit_db_pool` to avoid collision with the `db_pool` API fixture in
    tests/conftest.py.
    """
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)

    pool = await asyncpg.create_pool(
        host=host,
        port=int(port),
        user=postgres_container.username,
        password=postgres_container.password,
        database=postgres_container.dbname,
        min_size=1,
        max_size=3,
    )
    try:
        yield pool
    finally:
        await pool.close()


@asynccontextmanager
async def concurrent_trade(pool, *, quantity: int, status: str = "open"):
    """Insert a trade row on the shared pool and clean it up on exit.

    Pool tests have no transaction-rollback wrapper, so cleanup must be
    explicit. Yields the trade_id.
    """
    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, direction, entry_price, trading_account, status,
                initial_quantity, remaining_quantity,
                tighter_stop_triggered, manual, opened_at
            ) VALUES ($1, 'MES', 'long', 6000, 'Paper', $2,
                      $3, $3, FALSE, TRUE, NOW())
            """,
            trade_id,
            status,
            quantity,
        )
    try:
        yield trade_id
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
            await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
            await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


@pytest.fixture
async def db_with_sample_data(db):
    """
    Database connection with sample levels, zones, and prices data inserted.
    """
    # Insert sample levels
    await db.execute("""
        INSERT INTO levels (ticker, name, display_name, price, source, created_at)
        VALUES
            ('SPX', 'prior_rth_high', 'Prior RTH High', 6050.25, 'KDL', NOW() - INTERVAL '1 hour'),
            ('SPX', 'prior_rth_high', 'Prior RTH High', 6055.00, 'KDL', NOW()),
            ('SPX', 'prior_rth_low', 'Prior RTH Low', 5980.50, 'KDL', NOW()),
            ('SPX', '5m8EMA', '5min 8 EMA', 6010.00, 'MA', NOW()),
            ('SPY', 'prior_rth_high', 'Prior RTH High', 605.00, 'KDL', NOW())
    """)

    # Insert sample zones (both current and historical for test dates)
    await db.execute("""
        INSERT INTO zones (ticker, name, top_price, bottom_price, created_at)
        VALUES
            ('SPX', 'BullFVG', 6020.00, 6015.00, NOW()),
            ('SPX', 'BearFVG', 5990.00, 5985.00, NOW()),
            ('SPX', 'OldZone', 5900.00, 5895.00, NOW() - INTERVAL '1 day'),
            ('SPX', 'HistoricalDemand', 6000.00, 5995.00, '2025-01-15 14:30:00+00'),
            ('SPX', 'HistoricalSupply', 6050.00, 6045.00, '2025-01-15 14:30:00+00')
    """)

    # Insert sample MES prices for 2025-01-15 (sparse 5-minute intervals)
    # Market hours: 6:30 AM - 1:00 PM PT = 14:30 - 21:00 UTC (during PST)
    await db.execute("""
        INSERT INTO prices (ticker, price, source, created_at)
        VALUES
            ('MES', 5998.25, 'IBKR', '2025-01-15 14:30:00+00'),
            ('MES', 6001.25, 'IBKR', '2025-01-15 14:35:00+00'),
            ('MES', 6001.75, 'IBKR', '2025-01-15 14:40:00+00'),
            ('MES', 6000.50, 'IBKR', '2025-01-15 14:45:00+00'),
            ('MES', 6003.50, 'IBKR', '2025-01-15 14:50:00+00'),
            ('MES', 6007.00, 'IBKR', '2025-01-15 14:55:00+00'),
            ('MES', 6008.50, 'IBKR', '2025-01-15 15:00:00+00'),
            ('MES', 6006.25, 'IBKR', '2025-01-15 15:05:00+00'),
            ('MES', 6005.75, 'IBKR', '2025-01-15 15:10:00+00'),
            ('MES', 6005.50, 'IBKR', '2025-01-15 15:15:00+00'),
            ('MES', 6005.25, 'IBKR', '2025-01-15 15:20:00+00'),
            ('MES', 6002.75, 'IBKR', '2025-01-15 15:25:00+00'),
            ('MES', 5998.50, 'IBKR', '2025-01-15 15:30:00+00'),
            ('MES', 5999.75, 'IBKR', '2025-01-15 15:35:00+00'),
            ('MES', 6002.50, 'IBKR', '2025-01-15 15:40:00+00'),
            ('MES', 6002.50, 'IBKR', '2025-01-15 15:45:00+00'),
            ('MES', 6003.00, 'IBKR', '2025-01-15 15:50:00+00'),
            ('MES', 6006.75, 'IBKR', '2025-01-15 15:55:00+00'),
            ('MES', 6001.75, 'IBKR', '2025-01-15 16:00:00+00'),
            ('MES', 6009.50, 'IBKR', '2025-01-15 16:05:00+00')
    """)

    yield db


# =============================================================================
# Shared test helpers for DB-based tests
# =============================================================================

TEST_DATE = datetime(2026, 2, 10).date()
PT = PT_TZ


async def insert_test_trade(
    db,
    *,
    ticker: str = "MES",
    direction: str = "long",
    entry_price: float = 6000.0,
    status: str = "open",
    pnl_points: float | None = None,
    closed_at: datetime | None = None,
    opened_at: datetime | None = None,
    backtest_run_id=None,
    exit_settings: str = '{"stop_loss": {"initial": 100.0}}',
    quantity: int = 1,
    remaining_quantity: int | None = None,
    initial_quantity: int | None = None,
    limit_price: float | None = None,
    ibkr_entry_order_id: int | None = None,
    ibkr_stop_order_id: int | None = None,
) -> str:
    """Insert a trade into the real test DB and return its UUID string.

    Post-migration 145: trades.quantity / limit_price / expires_at are gone.
    limit_price is plumbed through to a keryx_orders entry leg when set.
    Bracket order ids are bigints (renamed from text in migration 145).
    """
    trade_id = uuid4()
    if opened_at is None:
        opened_at = datetime(2026, 2, 10, 7, 30, tzinfo=PT)
    if remaining_quantity is None:
        remaining_quantity = quantity
    if initial_quantity is None:
        initial_quantity = quantity

    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account,
            status, pnl_points, closed_at, opened_at, backtest_run_id,
            exit_settings, remaining_quantity, initial_quantity
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
        """,
        trade_id,
        ticker,
        direction,
        Decimal(str(entry_price)),
        "Test",
        status,
        Decimal(str(pnl_points)) if pnl_points is not None else None,
        closed_at,
        opened_at,
        backtest_run_id,
        exit_settings,
        remaining_quantity,
        initial_quantity,
    )
    # Stamp a single bracket row so find_by_order_id-based tests can still
    # locate the trade by entry/stop orderId. Also created when limit_price
    # is set (the entry-leg intent row needs a bracket FK).
    bracket_id = None
    needs_bracket = (
        ibkr_entry_order_id is not None or ibkr_stop_order_id is not None or limit_price is not None
    )
    if needs_bracket:
        bracket_row = await db.fetchrow(
            """
            INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
            VALUES ($1, 1, $2)
            RETURNING id
            """,
            trade_id,
            quantity,
        )
        bracket_id = bracket_row["id"] if bracket_row else None
    # Plumb the orderIds (and limit_price) through keryx_orders rows —
    # entry leg picks up ibkr_entry_order_id, stop_loss leg picks up
    # ibkr_stop_order_id. Tests can wire just one or both.
    if bracket_id is not None and (ibkr_entry_order_id is not None or limit_price is not None):
        await db.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, tif, ibkr_order_id
            ) VALUES ($1, $2, 'entry', $3, $4, $5, 'GTC', $6)
            ON CONFLICT (bracket_id, order_role) DO NOTHING
            """,
            trade_id,
            bracket_id,
            "LMT" if limit_price is not None else "MKT",
            Decimal(str(limit_price)) if limit_price is not None else None,
            quantity,
            ibkr_entry_order_id,
        )
    if bracket_id is not None and ibkr_stop_order_id is not None:
        await db.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id
            ) VALUES ($1, $2, 'stop_loss', 'STP', $3, 'GTC', $4)
            ON CONFLICT (bracket_id, order_role) DO NOTHING
            """,
            trade_id,
            bracket_id,
            quantity,
            ibkr_stop_order_id,
        )
    return str(trade_id)


async def insert_open_trade_with_empty_bracket(db) -> tuple[UUID, UUID]:
    """Insert an open trade plus one bare keryx_brackets row.

    Use when a test needs to attach its own keryx_orders legs (e.g. exercising
    `closure_ready` or `insert_leg` with custom role/status combinations).
    `insert_test_trade` plumbs entry/stop legs through ibkr_*_order_id kwargs,
    which is wrong for these scenarios — the test wants control of every leg.
    """
    trade_id_str = await insert_test_trade(db, status="open", ticker="MES")
    trade_id = UUID(trade_id_str)
    bracket_id = uuid4()
    await db.execute(
        """
        INSERT INTO keryx_brackets (id, trade_id, tp_rank, quantity)
        VALUES ($1, $2, 1, 1)
        """,
        bracket_id,
        trade_id,
    )
    return trade_id, bracket_id


async def insert_backtest_run(db, run_id=None, **overrides) -> str:
    """Insert a minimal backtest_runs row to satisfy FK constraints.

    Returns the run_id as a string.
    """
    if run_id is None:
        run_id = uuid4()
    date = overrides.get("date", TEST_DATE)
    config = overrides.get("config_snapshot", "{}")

    await db.execute(
        """
        INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
        VALUES ($1, $2::jsonb, $3, $3)
        """,
        run_id,
        config,
        date,
    )
    return str(run_id)


async def insert_alert_and_qualification(
    db,
    *,
    ticker: str = "MES",
    source: str = "FVGREV",
    direction: str = "long",
    price: float = 6000.0,
    backtest_run_id=None,
) -> tuple[str, str]:
    """Insert a trade_alert and a qualification with action='trade'.

    Returns (alert_id_str, qual_id_str). The `direction` kwarg accepts
    either trade-direction ('long'/'short') or alert-bias ('bullish'/'bearish')
    forms; it is normalized to bias for storage (post-migration 145 the
    column is `bias` constrained to bullish/bearish).
    """
    alert_id = uuid4()
    qual_id = uuid4()
    bias = {"long": "bullish", "short": "bearish"}.get(direction, direction)

    await db.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
        VALUES ($1, $2, $3, $4, $5, $6)
        """,
        alert_id,
        ticker,
        source,
        bias,
        Decimal(str(price)),
        f"{source}|{ticker}|{bias}|{price}",
    )
    await db.execute(
        """
        INSERT INTO trade_alert_qualifications
            (id, trade_alert_id, qualification_details, backtest_run_id)
        VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb, $3)
        """,
        qual_id,
        alert_id,
        backtest_run_id,
    )

    return str(alert_id), str(qual_id)


def make_profile_settings(**overrides) -> ProfileSettings:
    """Create a real ProfileSettings Pydantic model with sensible defaults.

    Override any nested field via kwargs:
        make_profile_settings(daily_loss_limit=500.0)
        make_profile_settings(ticker="MNQ", max_open_contracts_rth=5)
    """
    # Extract known shorthand overrides
    ticker = overrides.pop("ticker", "MES")
    quantity = overrides.pop("quantity", 1)
    stop_loss_initial = overrides.pop("stop_loss_initial", 10.0)
    max_open_contracts_rth = overrides.pop("max_open_contracts_rth", 3)
    daily_loss_limit = overrides.pop("daily_loss_limit", None)
    last_entry_time_during_rth = overrides.pop("last_entry_time_during_rth", "12:50")

    from schemas.trading_profiles import AlertTypesSettings, FVGREVAlertTypeConfig

    return ProfileSettings(
        position=PositionSettings(ticker=ticker, quantity=quantity),
        qualification=QualificationSettings(
            alert_types=AlertTypesSettings(
                fvgrev=FVGREVAlertTypeConfig(
                    enabled=True,
                    exit_settings=ExitSettings(
                        stop_loss=StopLossSettings(initial=stop_loss_initial)
                    ),
                )
            )
        ),
        management=ManagementSettings(
            max_open_contracts_rth=max_open_contracts_rth,
            daily_loss_limit=daily_loss_limit,
            last_entry_time_during_rth=last_entry_time_during_rth,
        ),
    )


def make_profile_config_service(settings: ProfileSettings | None = None) -> MagicMock:
    """Create a mock ProfileConfigService that returns real ProfileSettings.

    The service itself is mocked (it's a judgment-call boundary), but
    the settings it returns are real Pydantic models — not MagicMock.
    """
    if settings is None:
        settings = make_profile_settings()
    svc = MagicMock()
    svc.system_config = {"timezone": TIMEZONE_PT}
    svc.get_profile_settings = AsyncMock(return_value=settings)
    return svc


async def insert_test_level(
    db,
    *,
    ticker: str = "MES",
    name: str = "5m8EMA",
    price: float = 6000.0,
    source: str = "MA",
) -> None:
    """Insert a level row (e.g., EMA level) into the test DB."""
    await db.execute(
        """
        INSERT INTO levels (ticker, name, display_name, price, source, created_at)
        VALUES ($1, $2, $3, $4, $5, NOW())
        """,
        ticker,
        name,
        name,
        Decimal(str(price)),
        source,
    )
