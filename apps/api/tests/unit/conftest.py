"""
Unit Test Fixtures with Testcontainers

Provides a real PostgreSQL database for unit tests using testcontainers.
Each test runs in a transaction that gets rolled back for isolation.

Schema is loaded from db/init.sql + db/migrations/ to match production.
"""

from pathlib import Path

import asyncpg
import pytest
from testcontainers.postgres import PostgresContainer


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
async def db_with_sample_data(db):
    """
    Database connection with sample levels, zones, and prices data inserted.
    """
    # Insert sample levels
    await db.execute("""
        INSERT INTO levels (ticker, name, display_name, price, source, created_at)
        VALUES
            ('SPX', 'PrevHigh', 'Previous Day High', 6050.25, 'KDL', NOW() - INTERVAL '1 hour'),
            ('SPX', 'PrevHigh', 'Previous Day High', 6055.00, 'KDL', NOW()),
            ('SPX', 'PrevLow', 'Previous Day Low', 5980.50, 'KDL', NOW()),
            ('SPX', '5m8EMA', '5min 8 EMA', 6010.00, 'MA', NOW()),
            ('SPY', 'PrevHigh', 'Previous Day High', 605.00, 'KDL', NOW())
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

    # Insert sample MES1 prices for 2025-01-15 (sparse 5-minute intervals)
    # Market hours: 6:30 AM - 1:00 PM PT = 14:30 - 21:00 UTC (during PST)
    await db.execute("""
        INSERT INTO prices (ticker, price, source, created_at)
        VALUES
            ('MES1', 5998.25, 'SCHWAB', '2025-01-15 14:30:00+00'),
            ('MES1', 6001.25, 'SCHWAB', '2025-01-15 14:35:00+00'),
            ('MES1', 6001.75, 'SCHWAB', '2025-01-15 14:40:00+00'),
            ('MES1', 6000.50, 'SCHWAB', '2025-01-15 14:45:00+00'),
            ('MES1', 6003.50, 'SCHWAB', '2025-01-15 14:50:00+00'),
            ('MES1', 6007.00, 'SCHWAB', '2025-01-15 14:55:00+00'),
            ('MES1', 6008.50, 'SCHWAB', '2025-01-15 15:00:00+00'),
            ('MES1', 6006.25, 'SCHWAB', '2025-01-15 15:05:00+00'),
            ('MES1', 6005.75, 'SCHWAB', '2025-01-15 15:10:00+00'),
            ('MES1', 6005.50, 'SCHWAB', '2025-01-15 15:15:00+00'),
            ('MES1', 6005.25, 'SCHWAB', '2025-01-15 15:20:00+00'),
            ('MES1', 6002.75, 'SCHWAB', '2025-01-15 15:25:00+00'),
            ('MES1', 5998.50, 'SCHWAB', '2025-01-15 15:30:00+00'),
            ('MES1', 5999.75, 'SCHWAB', '2025-01-15 15:35:00+00'),
            ('MES1', 6002.50, 'SCHWAB', '2025-01-15 15:40:00+00'),
            ('MES1', 6002.50, 'SCHWAB', '2025-01-15 15:45:00+00'),
            ('MES1', 6003.00, 'SCHWAB', '2025-01-15 15:50:00+00'),
            ('MES1', 6006.75, 'SCHWAB', '2025-01-15 15:55:00+00'),
            ('MES1', 6001.75, 'SCHWAB', '2025-01-15 16:00:00+00'),
            ('MES1', 6009.50, 'SCHWAB', '2025-01-15 16:05:00+00')
    """)

    yield db
