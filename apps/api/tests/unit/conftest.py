"""
Unit Test Fixtures with Testcontainers

Provides a real PostgreSQL database for unit tests using testcontainers.
Each test runs in a transaction that gets rolled back for isolation.
"""

import asyncpg
import pytest
from testcontainers.postgres import PostgresContainer

# Minimal schema needed for repository tests
# NOTE: This must match db/schema.sql - use created_at, not timestamp
MINIMAL_SCHEMA = """
-- Levels table
CREATE TABLE IF NOT EXISTS levels (
    id SERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,
    ticker VARCHAR(20) NOT NULL,
    name VARCHAR(30) NOT NULL,
    price NUMERIC(10,2) NOT NULL,
    source VARCHAR(20),
    display_name VARCHAR(100),
    tv_alert_message TEXT
);

-- Zones table
CREATE TABLE IF NOT EXISTS zones (
    id SERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,
    ticker VARCHAR(20) NOT NULL,
    name VARCHAR(30) NOT NULL,
    top_price NUMERIC(10,2) NOT NULL,
    bottom_price NUMERIC(10,2) NOT NULL,
    invalidated_at TIMESTAMPTZ,
    tv_alert_message TEXT
);

-- Gaps table
CREATE TABLE IF NOT EXISTS gaps (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    ticker VARCHAR(20) NOT NULL,
    distance NUMERIC(10,2) NOT NULL,
    direction VARCHAR(10) NOT NULL,
    fill_price NUMERIC(10,2) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,
    filled_at TIMESTAMPTZ,
    tv_alert_message TEXT
);

-- Trade alerts table
CREATE TABLE IF NOT EXISTS trade_alerts (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,
    ticker VARCHAR(10) NOT NULL,
    source VARCHAR(50) NOT NULL,
    direction VARCHAR(10) NOT NULL,
    price NUMERIC(10,2) NOT NULL,
    tv_alert_message TEXT NOT NULL,
    icons VARCHAR(10),
    traded BOOLEAN DEFAULT FALSE
);

-- Trade alert confidences table
CREATE TABLE IF NOT EXISTS trade_alert_confidences (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    alert_id UUID NOT NULL,
    raw_score INTEGER NOT NULL,
    qualified_score INTEGER NOT NULL,
    qualification_details JSONB,
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,
    qualification_trace JSONB
);

-- Level alerts table
CREATE TABLE IF NOT EXISTS level_alerts (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    created_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,
    ticker VARCHAR(10) NOT NULL,
    source VARCHAR(50) NOT NULL,
    level_name VARCHAR(50) NOT NULL,
    level_price NUMERIC(10,2) NOT NULL,
    current_price NUMERIC(10,2) NOT NULL,
    distance NUMERIC(10,2) NOT NULL,
    proximity_type VARCHAR(20) NOT NULL,
    tv_alert_message TEXT NOT NULL,
    icons VARCHAR(10)
);

-- Trades table
CREATE TABLE IF NOT EXISTS trades (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    trade_alert_confidence_id UUID,
    opened_at TIMESTAMPTZ DEFAULT NOW() NOT NULL,
    ticker VARCHAR(20) NOT NULL,
    direction VARCHAR(10) NOT NULL,
    entry_price NUMERIC(10,2) NOT NULL,
    instrument_type VARCHAR(20) DEFAULT 'option' NOT NULL,
    contract_multiplier INTEGER DEFAULT 100,
    option_type VARCHAR(4),
    strike NUMERIC(10,2),
    entry_option_price NUMERIC(10,2),
    entry_delta NUMERIC(5,3),
    entry_time_value NUMERIC(10,2),
    profit_target_pct NUMERIC(5,2),
    stop_loss_pct NUMERIC(5,2),
    closed_at TIMESTAMPTZ,
    exit_price NUMERIC(10,2),
    exit_option_price NUMERIC(10,2),
    exit_reason VARCHAR(20),
    underlying_pnl NUMERIC(10,2),
    option_pnl_pct NUMERIC(10,2),
    option_pnl_dollars NUMERIC(10,2),
    status VARCHAR(10) DEFAULT 'open',
    breakeven_triggered BOOLEAN DEFAULT FALSE,
    max_drawdown_pct NUMERIC(10,2) DEFAULT 0,
    tags TEXT DEFAULT '',
    peak_pnl_pct NUMERIC(10,2) DEFAULT 0,
    management_mode VARCHAR(20),
    option_symbol VARCHAR(50),
    entry_order_id VARCHAR(50),
    exit_order_id VARCHAR(50),
    live BOOLEAN DEFAULT FALSE,
    price_source VARCHAR(20) DEFAULT 'live',
    schwab_account VARCHAR(50) NOT NULL,
    config_snapshot JSONB,
    entry_iv NUMERIC(6,3),
    entry_gamma NUMERIC(8,5),
    exit_iv NUMERIC(6,3),
    exit_gamma NUMERIC(8,5),
    target_mode VARCHAR(20) DEFAULT 'option_pct',
    spx_profit_target NUMERIC(10,2),
    spx_stop_loss NUMERIC(10,2),
    breakeven_mode VARCHAR(20) DEFAULT 'option_pct',
    spx_breakeven_price NUMERIC(10,2),
    manual BOOLEAN DEFAULT FALSE,
    entry_price_mode VARCHAR(20) DEFAULT 'market',
    limit_price NUMERIC(10,2),
    stop_loss_option_price NUMERIC(10,2),
    profit_target_option_price NUMERIC(10,2),
    entry_quote_source JSONB,
    exit_quote_source JSONB,
    ema_reclaim_start TIMESTAMPTZ,
    ema_reclaimed BOOLEAN DEFAULT FALSE
);

-- Underlying prices table
CREATE TABLE IF NOT EXISTS underlying_prices (
    id SERIAL PRIMARY KEY,
    "timestamp" TIMESTAMPTZ DEFAULT NOW() NOT NULL,
    ticker VARCHAR(20) NOT NULL,
    price NUMERIC(10,2) NOT NULL,
    timeframe VARCHAR(10),
    source VARCHAR(20) NOT NULL
);

-- Option quotes table
CREATE TABLE IF NOT EXISTS option_quotes (
    id SERIAL PRIMARY KEY,
    quote_time TIMESTAMPTZ NOT NULL,
    symbol VARCHAR(50),
    option_type VARCHAR(4) NOT NULL,
    strike NUMERIC(10,2) NOT NULL,
    underlying_price NUMERIC(10,2) NOT NULL,
    bid NUMERIC(10,2),
    ask NUMERIC(10,2),
    mid NUMERIC(10,2),
    last NUMERIC(10,2),
    delta NUMERIC(10,4),
    gamma NUMERIC(10,4),
    theta NUMERIC(10,4),
    vega NUMERIC(10,4),
    iv NUMERIC(10,4),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    ticker VARCHAR(20),
    volume INTEGER,
    source VARCHAR(20) DEFAULT 'schwab'
);

-- Daily reports table
CREATE TABLE IF NOT EXISTS daily_reports (
    id SERIAL PRIMARY KEY,
    report_date DATE NOT NULL UNIQUE,
    total_trades INTEGER,
    wins INTEGER,
    losses INTEGER,
    breakevens INTEGER DEFAULT 0,
    win_rate NUMERIC(5,2),
    total_pnl_pct NUMERIC(10,2),
    total_pnl_dollars NUMERIC(10,2),
    avg_win_pct NUMERIC(10,2),
    avg_loss_pct NUMERIC(10,2),
    profit_factor NUMERIC(10,2),
    largest_win_pct NUMERIC(10,2),
    largest_loss_pct NUMERIC(10,2),
    generated_at TIMESTAMPTZ DEFAULT NOW()
);
"""


def init_database_sync(host, port, user, password, database):
    """Initialize the database schema synchronously."""
    import psycopg2

    conn = psycopg2.connect(host=host, port=port, user=user, password=password, database=database)
    conn.autocommit = True
    cursor = conn.cursor()

    # Execute the minimal schema
    cursor.execute(MINIMAL_SCHEMA)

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
    Database connection with sample levels and zones data inserted.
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

    # Insert sample zones
    await db.execute("""
        INSERT INTO zones (ticker, name, top_price, bottom_price, created_at)
        VALUES
            ('SPX', 'BullFVG', 6020.00, 6015.00, NOW()),
            ('SPX', 'BearFVG', 5990.00, 5985.00, NOW()),
            ('SPX', 'OldZone', 5900.00, 5895.00, NOW() - INTERVAL '1 day')
    """)

    yield db
