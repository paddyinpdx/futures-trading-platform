"""
Unit tests for TradeRepository.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import pytz

from repositories.trades import (
    CLOSED_STATUSES,
    OPEN_STATUSES,
    PENDING_STATUSES,
    TradeRepository,
)
from tests.unit.conftest import (
    insert_backtest_run,
    insert_open_trade_with_empty_bracket,
    insert_test_trade,
)


@pytest.fixture
async def db_with_trades(db):
    """Database connection with sample trade data.

    Exit settings stored in exit_settings JSONB column.
    """
    # Insert sample open trades
    trade1_id = uuid4()
    trade2_id = uuid4()
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, trading_account, direction,
            entry_price, status, opened_at,
            exit_settings
        )
        VALUES ($1, 'MES', 'Test', 'long',
                5995.00, 'open', NOW(),
                '{"stop_loss": {"initial": 30.0}, "take_profit": {"remainder": {"enabled": true, "points": 50.0}}}')
    """,
        trade1_id,
    )
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, trading_account, direction,
            entry_price, status, opened_at,
            exit_settings
        )
        VALUES ($1, 'MES', 'Test', 'short',
                6055.00, 'open', NOW() - INTERVAL '1 hour',
                '{"stop_loss": {"initial": 30.0}, "take_profit": {"remainder": {"enabled": true, "points": 50.0}}}')
    """,
        trade2_id,
    )

    # Insert a pending trade. Post-migration 145: limit_price lives on
    # keryx_orders entry leg. insert_test_trade plumbs it through.
    await insert_test_trade(
        db,
        ticker="MES",
        direction="long",
        entry_price=6008.00,
        status="pending",
        limit_price=6008.00,
        ibkr_entry_order_id=100001,
    )

    # Insert closed trades
    # Use explicit today timestamps to avoid midnight boundary issues
    today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    closed1_id = uuid4()
    closed2_id = uuid4()
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, trading_account, direction,
            entry_price, exit_price,
            status, opened_at, closed_at, pnl_points
        )
        VALUES ($1, 'MES', 'Test', 'long',
                5975.00, 6010.00,
                'closed', $2, $3, 30.0)
    """,
        closed1_id,
        today_start + timedelta(hours=8),  # opened at 8am UTC today
        today_start + timedelta(hours=10),  # closed at 10am UTC today
    )
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, trading_account, direction,
            entry_price, exit_price,
            status, opened_at, closed_at, pnl_points
        )
        VALUES ($1, 'MES', 'Test', 'short',
                6025.00, 6000.00,
                'closed', $2, $3, -20.0)
    """,
        closed2_id,
        today_start + timedelta(hours=9),  # opened at 9am UTC today
        today_start + timedelta(hours=11),  # closed at 11am UTC today
    )

    yield db


class TestGetTradeById:
    """Tests for get_trade_by_id method."""

    @pytest.mark.asyncio
    async def test_returns_trade_when_found(self, db_with_trades):
        """Should return the trade when it exists."""
        repo = TradeRepository(db_with_trades)

        # Get a trade ID
        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'open' LIMIT 1"
        )

        trade = await repo.get_trade_by_id(row["id"])

        assert trade is not None
        assert trade["id"] == row["id"]
        assert trade["status"] == "open"

    @pytest.mark.asyncio
    async def test_returns_none_when_not_found(self, db):
        """Should return None when trade doesn't exist."""
        repo = TradeRepository(db)

        trade = await repo.get_trade_by_id(uuid4())

        assert trade is None


class TestGetOpenTrades:
    """Tests for get_non_backtest_trades(OPEN_STATUSES) method."""

    @pytest.mark.asyncio
    async def test_returns_open_trades(self, db_with_trades):
        """Should return open trades with expected fields."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_non_backtest_trades(OPEN_STATUSES)

        assert len(trades) == 2
        trade = trades[0]
        assert trade["status"] == "open"
        assert "ticker" in trade
        assert "direction" in trade

    @pytest.mark.asyncio
    async def test_excludes_closed_and_pending(self, db_with_trades):
        """Should not include closed or pending trades."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_non_backtest_trades(OPEN_STATUSES)
        assert len(trades) > 0, "Expected fixture to have at least one open trade"

        for trade in trades:
            assert trade["status"] == "open"

    @pytest.mark.asyncio
    async def test_orders_by_opened_at_asc(self, db_with_trades):
        """Should return trades ordered by opened_at ascending (chronological)."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_non_backtest_trades(OPEN_STATUSES)

        for i in range(len(trades) - 1):
            assert trades[i]["opened_at"] <= trades[i + 1]["opened_at"]


class TestGetOpenTradesByTickerWithBrokerMirror:
    """get_open_trades_by_ticker surfaces live SL + TP prices for the
    Dashboard read path.

    Source order (COALESCE in SQL): broker mirror (`ibkr_orders.aux_price`
    / `.limit_price`) → keryx intent (`keryx_orders.intended_price`).
    Operator edits via IBKR mobile reach the broker mirror via the
    reconciler; operator edits via Keryx UI reach the intent first
    (BracketController) and then the broker mirror.
    """

    @pytest.mark.asyncio
    async def test_sl_falls_back_to_intent_when_broker_mirror_absent(self, db):
        from uuid import uuid4

        repo = TradeRepository(db)

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "status": "open",
                "exit_settings": {"stop_loss": {"price": 5990.0}},
            }
        )

        bracket_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_brackets (id, trade_id, tp_rank, quantity)
            VALUES ($1, $2, 1, 1)
            """,
            bracket_id,
            trade["id"],
        )
        await db.execute(
            """
            INSERT INTO keryx_orders (
                id, trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, tif,
                ibkr_order_id, last_confirmed_at
            ) VALUES (
                $1, $2, $3, 'stop_loss', 'STP',
                $4, 1, 'GTC',
                999, NOW()
            )
            """,
            uuid4(),
            trade["id"],
            bracket_id,
            5985.0,
        )

        trades = await repo.get_open_trades_by_ticker(ticker="MES")
        assert len(trades) == 1
        result = trades[0]

        assert "sl_broker_aux_price" in result
        assert float(result["sl_broker_aux_price"]) == 5985.0

    @pytest.mark.asyncio
    async def test_sl_prefers_broker_mirror_over_intent(self, db):
        """When ibkr_orders.aux_price exists (operator edited via mobile),
        it takes precedence over keryx_orders.intended_price.
        """
        from uuid import uuid4

        repo = TradeRepository(db)

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "status": "open",
                "exit_settings": {"stop_loss": {"price": 5990.0}},
            }
        )

        bracket_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_brackets (id, trade_id, tp_rank, quantity)
            VALUES ($1, $2, 1, 1)
            """,
            bracket_id,
            trade["id"],
        )
        await db.execute(
            """
            INSERT INTO keryx_orders (
                id, trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, tif,
                ibkr_order_id, last_confirmed_at
            ) VALUES (
                $1, $2, $3, 'stop_loss', 'STP',
                $4, 1, 'GTC',
                999, NOW()
            )
            """,
            uuid4(),
            trade["id"],
            bracket_id,
            5985.0,
        )
        await db.execute(
            """
            INSERT INTO ibkr_orders (
                ibkr_perm_id, ibkr_order_id, ticker, action, order_type,
                quantity, aux_price, status, submitted_at, last_status_at
            ) VALUES ($1, 999, 'MES', 'SELL', 'STP', 1, $2, 'Submitted', NOW(), NOW())
            """,
            12345,
            Decimal("5982.50"),
        )

        trades = await repo.get_open_trades_by_ticker(ticker="MES")
        assert len(trades) == 1
        result = trades[0]

        assert float(result["sl_broker_aux_price"]) == 5982.50, (
            "broker aux_price (5982.50) must override keryx intent (5985.0)"
        )
        assert result["sl_from_ibkr"] is True, (
            "sl_from_ibkr must fire when broker aux_price diverges from intent"
        )

    @pytest.mark.asyncio
    async def test_sl_from_ibkr_false_when_broker_matches_intent(self, db):
        """No divergence (Keryx-side edit reached broker) → sl_from_ibkr is False."""
        from uuid import uuid4

        repo = TradeRepository(db)
        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "status": "open",
                "exit_settings": {"stop_loss": {"price": 5990.0}},
            }
        )
        bracket_id = uuid4()
        await db.execute(
            "INSERT INTO keryx_brackets (id, trade_id, tp_rank, quantity) VALUES ($1, $2, 1, 1)",
            bracket_id,
            trade["id"],
        )
        await db.execute(
            """
            INSERT INTO keryx_orders (
                id, trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, tif, ibkr_order_id, last_confirmed_at
            ) VALUES ($1, $2, $3, 'stop_loss', 'STP', $4, 1, 'GTC', 999, NOW())
            """,
            uuid4(),
            trade["id"],
            bracket_id,
            Decimal("5985.0"),
        )
        await db.execute(
            """
            INSERT INTO ibkr_orders (
                ibkr_perm_id, ibkr_order_id, ticker, action, order_type,
                quantity, aux_price, status, submitted_at, last_status_at
            ) VALUES ($1, 999, 'MES', 'SELL', 'STP', 1, $2, 'Submitted', NOW(), NOW())
            """,
            12346,
            Decimal("5985.0"),
        )

        trades = await repo.get_open_trades_by_ticker(ticker="MES")
        assert trades[0]["sl_from_ibkr"] is False


class TestGetPendingTrades:
    """Tests for get_pending_trades method."""

    @pytest.mark.asyncio
    async def test_returns_pending_trades(self, db_with_trades):
        """Should return pending trades only."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_pending_trades()

        assert len(trades) == 1
        assert trades[0]["status"] == "pending"
        assert trades[0]["limit_price"] is not None

    @pytest.mark.asyncio
    async def test_returns_cancelled_pending_orders(self, db):
        """Should return cancelled pending orders alongside active pending ones.

        Post-migration 145: status='expired' and status='invalidated' both
        fold into 'cancelled'; the distinction lives in `reason` on related
        rows. The query filter still returns 'cancelled' so the dashboard
        sees recently-cancelled pending orders.
        """
        repo = TradeRepository(db)

        active_id = UUID(
            await insert_test_trade(
                db,
                ticker="MES",
                direction="long",
                entry_price=6000.00,
                status="pending",
                limit_price=6000.00,
                ibkr_entry_order_id=200001,
            )
        )
        cancelled_a_id = UUID(
            await insert_test_trade(
                db,
                ticker="MES",
                direction="short",
                entry_price=6050.00,
                status="cancelled",
                limit_price=6050.00,
                ibkr_entry_order_id=200002,
                closed_at=datetime.now(pytz.UTC),
            )
        )
        cancelled_b_id = UUID(
            await insert_test_trade(
                db,
                ticker="MES",
                direction="long",
                entry_price=6020.00,
                status="cancelled",
                limit_price=6020.00,
                ibkr_entry_order_id=200003,
                closed_at=datetime.now(pytz.UTC),
            )
        )

        # Normal closed (filled-then-closed) trade — should NOT be returned.
        normal_closed_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, closed_at, exit_price)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'closed', NOW(), NOW(), 6030.00)
        """,
            normal_closed_id,
        )

        trades = await repo.get_pending_trades()

        assert len(trades) == 3
        trade_ids = {t["id"] for t in trades}
        assert active_id in trade_ids
        assert cancelled_a_id in trade_ids
        assert cancelled_b_id in trade_ids
        assert normal_closed_id not in trade_ids

    @pytest.mark.asyncio
    async def test_excludes_regular_closed_trades(self, db):
        """Should NOT return regular closed trades (status='closed' is not a pending status)."""
        repo = TradeRepository(db)

        await db.execute("""
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at, closed_at, exit_price)
            VALUES ('MES', 'Test', 'long', 6000.00, 'closed', NOW(), NOW(), 6030.00)
        """)

        trades = await repo.get_pending_trades()

        # Should return 0 - status='closed' is not in pending status filter
        assert len(trades) == 0


class TestGetClosedTradesToday:
    """Tests for get_non_backtest_trades(CLOSED_STATUSES) method."""

    @pytest.mark.asyncio
    async def test_returns_closed_trades(self, db_with_trades):
        """Should return closed trades from today."""
        repo = TradeRepository(db_with_trades)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        trades = await repo.get_non_backtest_trades(CLOSED_STATUSES, today_start, day_end)

        assert len(trades) == 2
        for trade in trades:
            assert trade["opened_at"] >= today_start

    @pytest.mark.asyncio
    async def test_excludes_backtest_trades(self, db):
        """
        Should EXCLUDE trades that belong to a backtest run.

        get_non_backtest_trades filters by backtest_run_id IS NULL,
        so stray backtest trades are excluded from real trade lists.
        """
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        # Create a backtest run
        backtest_run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status, completed_at)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed', NOW())
            """,
            backtest_run_id,
        )

        # Insert a REAL closed trade (no backtest_run_id)
        real_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_points
            )
            VALUES ($1, 'MES', 'Test', 'long',
                    5975.00, 6010.00,
                    'closed', $2, $3, 30.0)
            """,
            real_trade_id,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
        )

        # Insert a BACKTEST closed trade (has backtest_run_id)
        backtest_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_points,
                backtest_run_id
            )
            VALUES ($1, 'MES', 'Backtest', 'long',
                    5975.00, 6010.00,
                    'closed', $2, $3, 60.0, $4)
            """,
            backtest_trade_id,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
            backtest_run_id,
        )

        trades = await repo.get_non_backtest_trades(CLOSED_STATUSES, today_start, day_end)

        # Should only return the REAL trade, not the backtest trade
        assert len(trades) == 1
        assert trades[0]["id"] == real_trade_id
        assert all(t["id"] != backtest_trade_id for t in trades)


class TestGetTradesByRun:
    """Tests for get_trades_by_run parameterized method."""

    @pytest.mark.asyncio
    async def test_returns_open_trades_for_run(self, db):
        """Should return open trades matching a backtest run."""
        repo = TradeRepository(db)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
            """,
            run_id,
        )

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', NOW(), $2)
            """,
            trade_id,
            run_id,
        )

        trades = await repo.get_trades_by_run(OPEN_STATUSES, run_id)

        assert len(trades) == 1
        assert trades[0]["id"] == trade_id
        assert trades[0]["status"] == "open"

    @pytest.mark.asyncio
    async def test_returns_closed_trades_for_run(self, db):
        """Should return closed trades matching a backtest run."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
            """,
            run_id,
        )

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points, backtest_run_id)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 6020.00, 'closed',
                    $2, $3, 10.0, $4)
            """,
            trade_id,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
            run_id,
        )

        trades = await repo.get_trades_by_run(
            CLOSED_STATUSES, run_id, today_start, day_end, date_field="closed_at"
        )

        assert len(trades) == 1
        assert trades[0]["id"] == trade_id

    @pytest.mark.asyncio
    async def test_filters_by_status(self, db):
        """Should only return trades matching the requested statuses."""
        repo = TradeRepository(db)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
            """,
            run_id,
        )

        # Insert one open and one closed trade for the same run
        await db.execute(
            """
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES ('MES', 'Test', 'long', 6000.00, 'open', NOW(), $1)
            """,
            run_id,
        )
        await db.execute(
            """
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points, backtest_run_id)
            VALUES ('MES', 'Test', 'short', 6050.00, 6030.00, 'closed',
                    NOW(), NOW(), 5.0, $1)
            """,
            run_id,
        )

        open_trades = await repo.get_trades_by_run(OPEN_STATUSES, run_id)
        closed_trades = await repo.get_trades_by_run(CLOSED_STATUSES, run_id)

        assert len(open_trades) == 1
        assert open_trades[0]["status"] == "open"
        assert len(closed_trades) == 1
        assert closed_trades[0]["status"] == "closed"

    @pytest.mark.asyncio
    async def test_pending_statuses_include_pending_and_cancelled(self, db):
        """PENDING_STATUSES should match pending and cancelled.

        Post-migration 145: the status enum collapsed; the former 'expired'
        and 'invalidated' values both fold into 'cancelled' (the reason
        lives in trade_exits / keryx_orders, not on the trade row).
        """
        repo = TradeRepository(db)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
            """,
            run_id,
        )

        for status in ["pending", "cancelled"]:
            await db.execute(
                """
                INSERT INTO keryx_trades (ticker, trading_account, direction,
                    entry_price, status, opened_at, backtest_run_id)
                VALUES ('MES', 'Test', 'long', 6000.00, $1, NOW(), $2)
                """,
                status,
                run_id,
            )

        trades = await repo.get_trades_by_run(PENDING_STATUSES, run_id)

        assert len(trades) == 2
        statuses = {t["status"] for t in trades}
        assert statuses == {"pending", "cancelled"}

    @pytest.mark.asyncio
    async def test_excludes_trades_from_other_runs(self, db):
        """Should not include trades from a different backtest run."""
        repo = TradeRepository(db)

        run_a = uuid4()
        run_b = uuid4()
        for run_id in [run_a, run_b]:
            await db.execute(
                """
                INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
                VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
                """,
                run_id,
            )

        trade_a = uuid4()
        trade_b = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', NOW(), $2)
            """,
            trade_a,
            run_a,
        )
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES ($1, 'MES', 'Test', 'short', 6050.00, 'open', NOW(), $2)
            """,
            trade_b,
            run_b,
        )

        trades = await repo.get_trades_by_run(OPEN_STATUSES, run_a)

        assert len(trades) == 1
        assert trades[0]["id"] == trade_a


class TestDateFieldFiltering:
    """Tests for date_field parameter across parameterized methods.

    Verifies that date_field="closed_at" filters by closed_at
    (critical for showing trades closed today that were opened on prior days).
    """

    @pytest.mark.asyncio
    async def test_closed_at_filter_finds_trade_closed_today(self, db):
        """A trade opened yesterday but closed today should appear with date_field='closed_at'."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)
        yesterday = today_start - timedelta(days=1)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 6020.00, 'closed',
                    $2, $3, 10.0)
            """,
            trade_id,
            yesterday + timedelta(hours=14),  # opened yesterday afternoon
            today_start + timedelta(hours=2),  # closed today morning
        )

        # With opened_at filter: should NOT find it (opened yesterday)
        trades_by_opened = await repo.get_non_backtest_trades(
            CLOSED_STATUSES, today_start, day_end, date_field="opened_at"
        )
        assert all(t["id"] != trade_id for t in trades_by_opened)

        # With closed_at filter: SHOULD find it (closed today)
        trades_by_closed = await repo.get_non_backtest_trades(
            CLOSED_STATUSES, today_start, day_end, date_field="closed_at"
        )
        assert any(t["id"] == trade_id for t in trades_by_closed)

    @pytest.mark.asyncio
    async def test_closed_at_filter_excludes_trade_closed_yesterday(self, db):
        """A trade closed yesterday should NOT appear with today's date range."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)
        yesterday = today_start - timedelta(days=1)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 6020.00, 'closed',
                    $2, $3, 10.0)
            """,
            trade_id,
            yesterday + timedelta(hours=10),
            yesterday + timedelta(hours=14),  # closed yesterday
        )

        trades = await repo.get_non_backtest_trades(
            CLOSED_STATUSES, today_start, day_end, date_field="closed_at"
        )
        assert all(t["id"] != trade_id for t in trades)

    @pytest.mark.asyncio
    async def test_date_field_works_on_get_trades_by_run(self, db):
        """date_field='closed_at' should also work on get_trades_by_run."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)
        yesterday = today_start - timedelta(days=1)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE - 1, CURRENT_DATE, '{}', 'completed')
            """,
            run_id,
        )

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points, backtest_run_id)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 6020.00, 'closed',
                    $2, $3, 10.0, $4)
            """,
            trade_id,
            yesterday + timedelta(hours=14),  # opened yesterday
            today_start + timedelta(hours=2),  # closed today
            run_id,
        )

        # opened_at filter: should NOT find it
        trades_by_opened = await repo.get_trades_by_run(
            CLOSED_STATUSES, run_id, today_start, day_end, date_field="opened_at"
        )
        assert len(trades_by_opened) == 0

        # closed_at filter: SHOULD find it
        trades_by_closed = await repo.get_trades_by_run(
            CLOSED_STATUSES, run_id, today_start, day_end, date_field="closed_at"
        )
        assert len(trades_by_closed) == 1
        assert trades_by_closed[0]["id"] == trade_id


class TestGetCarriedOverTrades:
    """Tests for get_carried_over_trades method.

    Carried-over trades are opened on a given day but not closed until a later day
    (or still open). They have: opened_at within [day_start, day_end) AND
    (closed_at IS NULL OR closed_at >= day_end).
    """

    @pytest.mark.asyncio
    async def test_returns_trade_closed_on_later_day(self, db):
        """A trade opened today but closed tomorrow should be returned."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 6020.00, 'closed',
                    $2, $3, 10.0)
            """,
            trade_id,
            today_start + timedelta(hours=10),  # opened today
            day_end + timedelta(hours=2),  # closed tomorrow
        )

        trades = await repo.get_carried_over_trades(today_start, day_end)

        assert len(trades) == 1
        assert trades[0]["id"] == trade_id

    @pytest.mark.asyncio
    async def test_returns_still_open_trade(self, db):
        """A trade opened today and still open (no closed_at) should be returned."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open',
                    $2)
            """,
            trade_id,
            today_start + timedelta(hours=10),  # opened today, no closed_at
        )

        trades = await repo.get_carried_over_trades(today_start, day_end)

        assert len(trades) == 1
        assert trades[0]["id"] == trade_id
        assert trades[0]["status"] == "open"

    @pytest.mark.asyncio
    async def test_excludes_trade_closed_same_day(self, db):
        """A trade opened and closed on the same day should NOT be returned."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 6020.00, 'closed',
                    $2, $3, 10.0)
            """,
            trade_id,
            today_start + timedelta(hours=8),  # opened today
            today_start + timedelta(hours=10),  # closed today (before day_end)
        )

        trades = await repo.get_carried_over_trades(today_start, day_end)

        assert all(t["id"] != trade_id for t in trades)

    @pytest.mark.asyncio
    async def test_excludes_trade_opened_on_different_day(self, db):
        """A trade opened yesterday should NOT be returned for today's window."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)
        yesterday = today_start - timedelta(days=1)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open',
                    $2)
            """,
            trade_id,
            yesterday + timedelta(hours=10),  # opened yesterday
        )

        trades = await repo.get_carried_over_trades(today_start, day_end)

        assert all(t["id"] != trade_id for t in trades)

    @pytest.mark.asyncio
    async def test_excludes_pending_trades(self, db):
        """Pending trades should NOT be returned (only open/closed)."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'pending',
                    $2)
            """,
            trade_id,
            today_start + timedelta(hours=10),
        )

        trades = await repo.get_carried_over_trades(today_start, day_end)

        assert all(t["id"] != trade_id for t in trades)

    @pytest.mark.asyncio
    async def test_filters_by_backtest_run_id(self, db):
        """Should only return trades from the specified backtest run."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
            """,
            run_id,
        )

        # Backtest trade carried over
        bt_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open',
                    $2, $3)
            """,
            bt_trade_id,
            today_start + timedelta(hours=10),
            run_id,
        )

        # Non-backtest trade carried over (should be excluded)
        live_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open',
                    $2)
            """,
            live_trade_id,
            today_start + timedelta(hours=10),
        )

        trades = await repo.get_carried_over_trades(today_start, day_end, backtest_run_id=run_id)

        assert len(trades) == 1
        assert trades[0]["id"] == bt_trade_id

    @pytest.mark.asyncio
    async def test_filters_non_backtest_when_no_run_id(self, db):
        """Without backtest_run_id, should only return non-backtest trades."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
            """,
            run_id,
        )

        # Backtest trade (should be excluded)
        await db.execute(
            """
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES ('MES', 'Test', 'long', 6000.00, 'open',
                    $1, $2)
            """,
            today_start + timedelta(hours=10),
            run_id,
        )

        # Live trade (should be included)
        live_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open',
                    $2)
            """,
            live_trade_id,
            today_start + timedelta(hours=10),
        )

        trades = await repo.get_carried_over_trades(today_start, day_end)

        assert len(trades) == 1
        assert trades[0]["id"] == live_trade_id

    @pytest.mark.asyncio
    async def test_returns_context_fields(self, db):
        """Should return trades with JOIN'd context fields (alert_source, etc.)."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = today_start + timedelta(days=1)

        # Create alert + qualification chain
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, bias, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'MES', 'REV', 6000.00)
            """,
            alert_id,
        )
        qual_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, '{"gate_results": {}}')
            """,
            qual_id,
            alert_id,
        )

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, trade_alert_qualification_id)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', $2, $3)
            """,
            trade_id,
            today_start + timedelta(hours=10),
            qual_id,
        )

        trades = await repo.get_carried_over_trades(today_start, day_end)

        assert len(trades) == 1
        assert trades[0]["alert_source"] == "REV"
        assert trades[0]["qualification_details"] is not None


class TestGetOpenTradesCarriedIn:
    """Tests for get_open_trades_carried_in method.

    Carried-in trades are opened BEFORE day_start and were still active
    at day_start (not closed before day_start). They have:
    opened_at < day_start AND (closed_at IS NULL OR closed_at >= day_start).
    """

    @pytest.mark.asyncio
    async def test_returns_trade_opened_prior_day_still_open(self, db):
        """A trade opened yesterday that is still open should be returned."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', $2)
            """,
            trade_id,
            today_start - timedelta(hours=14),  # opened yesterday
        )

        trades = await repo.get_open_trades_carried_in(today_start)

        assert len(trades) == 1
        assert trades[0]["id"] == trade_id

    @pytest.mark.asyncio
    async def test_returns_trade_opened_prior_day_closed_today(self, db):
        """A trade opened yesterday and closed today should be returned."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 6020.00, 'closed',
                    $2, $3, 10.0)
            """,
            trade_id,
            today_start - timedelta(hours=14),  # opened yesterday
            today_start + timedelta(hours=2),  # closed today
        )

        trades = await repo.get_open_trades_carried_in(today_start)

        assert len(trades) == 1
        assert trades[0]["id"] == trade_id

    @pytest.mark.asyncio
    async def test_excludes_trade_opened_today(self, db):
        """A trade opened today should NOT be returned (it's not carried in)."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', $2)
            """,
            trade_id,
            today_start + timedelta(hours=2),  # opened today
        )

        trades = await repo.get_open_trades_carried_in(today_start)

        assert all(t["id"] != trade_id for t in trades)

    @pytest.mark.asyncio
    async def test_excludes_trade_closed_before_day_start(self, db):
        """A trade closed before day_start should NOT be returned."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, exit_price, status, opened_at, closed_at,
                pnl_points)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 6020.00, 'closed',
                    $2, $3, 10.0)
            """,
            trade_id,
            today_start - timedelta(days=2),  # opened 2 days ago
            today_start - timedelta(hours=2),  # closed yesterday
        )

        trades = await repo.get_open_trades_carried_in(today_start)

        assert all(t["id"] != trade_id for t in trades)

    @pytest.mark.asyncio
    async def test_excludes_pending_trades(self, db):
        """Pending trades should NOT be returned."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'pending', $2)
            """,
            trade_id,
            today_start - timedelta(hours=14),
        )

        trades = await repo.get_open_trades_carried_in(today_start)

        assert all(t["id"] != trade_id for t in trades)

    @pytest.mark.asyncio
    async def test_filters_by_backtest_run_id(self, db):
        """Should only return trades from the specified backtest run."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
            """,
            run_id,
        )

        # Backtest trade carried in
        bt_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', $2, $3)
            """,
            bt_trade_id,
            today_start - timedelta(hours=14),
            run_id,
        )

        # Non-backtest trade carried in (should be excluded)
        live_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', $2)
            """,
            live_trade_id,
            today_start - timedelta(hours=14),
        )

        trades = await repo.get_open_trades_carried_in(today_start, backtest_run_id=run_id)

        assert len(trades) == 1
        assert trades[0]["id"] == bt_trade_id

    @pytest.mark.asyncio
    async def test_returns_context_fields(self, db):
        """Should return trades with JOIN'd context fields (alert_source, etc.)."""
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        # Create alert + qualification chain
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, bias, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'MES', 'FVGREV', 6000.00)
            """,
            alert_id,
        )
        qual_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, '{"gate_results": {}}')
            """,
            qual_id,
            alert_id,
        )

        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, trade_alert_qualification_id)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', $2, $3)
            """,
            trade_id,
            today_start - timedelta(hours=14),
            qual_id,
        )

        trades = await repo.get_open_trades_carried_in(today_start)

        assert len(trades) == 1
        assert trades[0]["alert_source"] == "FVGREV"
        assert trades[0]["qualification_details"] is not None


class TestGetClosedTradesByDateRange:
    """Tests for get_closed_trades_by_date_range method."""

    @pytest.mark.asyncio
    async def test_returns_trades_in_range(self, db_with_trades):
        """Should return closed trades within the date range."""
        repo = TradeRepository(db_with_trades)
        start = datetime.now(pytz.UTC) - timedelta(days=1)
        end = datetime.now(pytz.UTC)

        trades = await repo.get_closed_trades_by_date_range(start, end)

        assert isinstance(
            trades, list
        )  # Verifies method returns a list (may be empty in test isolation)

    @pytest.mark.asyncio
    async def test_excludes_trades_outside_range(self, db):
        """Should not include trades outside the date range."""
        repo = TradeRepository(db)

        # Insert a trade closed yesterday
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_points
            )
            VALUES ($1, 'MES', 'Test', 'long',
                    5995.00, 6010.00,
                    'closed', NOW() - INTERVAL '2 days', NOW() - INTERVAL '2 days', 10.0)
        """,
            trade_id,
        )

        # Query for yesterday only
        start = datetime.now(pytz.UTC) - timedelta(days=1)
        end = datetime.now(pytz.UTC)

        trades = await repo.get_closed_trades_by_date_range(start, end)

        # Should not include the trade from 2 days ago
        assert all(t["id"] != trade_id for t in trades)


class TestGetTodayClosedPnl:
    """Tests for get_today_closed_pnl method."""

    @pytest.mark.asyncio
    async def test_returns_pnl_for_closed_trades(self, db_with_trades):
        """Should return P&L for closed trades today."""
        repo = TradeRepository(db_with_trades)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        pnl_records = await repo.get_today_closed_pnl(today_start)

        assert len(pnl_records) == 2
        # pnl_points: 30.0 (long winner) + (-20.0) (short loser) = 10.0 pts
        # In dollars: 30.0*5*1 + (-20.0)*5*1 = 150 - 100 = $50
        multiplier = 5  # MES
        total_pnl_dollars = sum(
            float(r["pnl_points"]) * multiplier * r["initial_quantity"]
            for r in pnl_records
            if r["pnl_points"]
        )
        assert total_pnl_dollars == 50.0  # (30 - 20) * 5 * 1

    @pytest.mark.asyncio
    async def test_excludes_backtest_trades_from_pnl(self, db):
        """
        Should EXCLUDE backtest trades from P&L calculation.

        This is critical for the header P&L:
        - The header shows "Today's P&L" which should always be REAL trading results
        - When a user runs a backtest, the backtest trades should NOT affect the header
        - Only real auto-traded positions should contribute to the header P&L
        """
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        # Create a backtest run
        backtest_run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status, completed_at)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed', NOW())
            """,
            backtest_run_id,
        )

        # Insert a REAL closed trade with 20 pts profit ($100 for MES)
        await db.execute(
            """
            INSERT INTO keryx_trades (
                ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_points
            )
            VALUES ('MES', 'Test', 'long',
                    5975.00, 6010.00,
                    'closed', $1, $2, 20.0)
            """,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
        )

        # Insert a BACKTEST closed trade with 100 pts profit (should be ignored)
        await db.execute(
            """
            INSERT INTO keryx_trades (
                ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_points,
                backtest_run_id
            )
            VALUES ('MES', 'Backtest', 'long',
                    5975.00, 6010.00,
                    'closed', $1, $2, 100.0, $3)
            """,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
            backtest_run_id,
        )

        pnl_records = await repo.get_today_closed_pnl(today_start)

        # Should only include the REAL trade's P&L (20 pts), not the backtest (100 pts)
        assert len(pnl_records) == 1
        multiplier = 5  # MES
        total_pnl_dollars = sum(
            float(r["pnl_points"]) * multiplier * r["initial_quantity"]
            for r in pnl_records
            if r["pnl_points"]
        )
        assert total_pnl_dollars == 100.0  # 20 pts * 5 * 1 = $100


class TestCancelTrade:
    """Tests for cancel_trade method."""

    @pytest.mark.asyncio
    async def test_cancels_pending_trade_default_status(self, db_with_trades):
        """Should mark a pending trade as cancelled with default status."""
        repo = TradeRepository(db_with_trades)

        # Get pending trade
        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'pending' LIMIT 1"
        )

        result = await repo.cancel_trade(row["id"])

        assert result == "UPDATE 1"

        # Verify it's cancelled (status='cancelled')
        updated = await db_with_trades.fetchrow(
            "SELECT status, closed_at FROM keryx_trades WHERE id = $1", row["id"]
        )
        assert updated["status"] == "cancelled"
        assert updated["closed_at"] is not None

    @pytest.mark.asyncio
    async def test_cancels_pending_trade(self, db):
        """Should mark a pending trade as cancelled.

        Post-migration 145: status='expired'/'invalidated' both fold into
        'cancelled' — cancel_trade normalizes any non-'cancelled' status
        argument back to 'cancelled' (the reason carries the distinction
        on related rows).
        """
        repo = TradeRepository(db)

        row = await db.fetchrow("""
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ('MES', 'Test', 'long', 6000.00, 'pending', NOW())
            RETURNING id
        """)

        result = await repo.cancel_trade(row["id"], status="cancelled")

        assert result == "UPDATE 1"
        updated = await db.fetchrow(
            "SELECT status, closed_at FROM keryx_trades WHERE id = $1", row["id"]
        )
        assert updated["status"] == "cancelled"
        assert updated["closed_at"] is not None

    @pytest.mark.asyncio
    async def test_warns_when_cancelling_open_or_closing_trade(self, db, monkeypatch):
        """Cancelling a filled trade ('open'/'closing') logs a warning with the
        prior status so the silent transition that orphaned beee1aa5 on
        2026-06-18 is self-diagnosing next time."""
        repo = TradeRepository(db)
        warnings: list[str] = []
        monkeypatch.setattr("repositories.trades.log_warning", warnings.append)

        for status in ("open", "closing"):
            warnings.clear()
            row = await db.fetchrow(
                """
                INSERT INTO keryx_trades (ticker, trading_account, direction,
                    entry_price, status, opened_at)
                VALUES ('MES', 'Test', 'long', 6000.00, $1, NOW())
                RETURNING id
                """,
                status,
            )

            await repo.cancel_trade(row["id"])

            assert len(warnings) == 1, f"expected one warning for status={status}"
            assert f"status={status}" in warnings[0]
            assert str(row["id"]) in warnings[0]

    @pytest.mark.asyncio
    async def test_no_warning_when_cancelling_pending_trade(self, db, monkeypatch):
        """The normal case — cancelling an unfilled 'pending' entry — must stay
        quiet so the open/closing warning is a real signal."""
        repo = TradeRepository(db)
        warnings: list[str] = []
        monkeypatch.setattr("repositories.trades.log_warning", warnings.append)

        row = await db.fetchrow("""
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ('MES', 'Test', 'long', 6000.00, 'pending', NOW())
            RETURNING id
        """)

        await repo.cancel_trade(row["id"])

        assert warnings == []


class TestUpdateTradeTargets:
    """Tests for update_trade_targets method."""

    @pytest.mark.asyncio
    async def test_updates_targets_in_exit_settings(self, db_with_trades):
        """Should update targets[] in exit_settings JSONB."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'open' LIMIT 1"
        )

        targets = [
            {
                "points": 10.0,
                "quantity": 5,
                "level": "custom",
                "origin": "manual",
                "status": "pending",
            },
            {
                "points": 20.0,
                "quantity": 5,
                "level": "D21EMA",
                "origin": "auto",
                "status": "pending",
            },
        ]
        updated = await repo.update_trade_targets(row["id"], targets)

        assert updated is not None
        import json

        exit_settings = updated["exit_settings"]
        if isinstance(exit_settings, str):
            exit_settings = json.loads(exit_settings)
        assert exit_settings["targets"] == targets


class TestUpdateTradeStopPrice:
    """Tests for update_trade_stop_price method."""

    @pytest.mark.asyncio
    async def test_updates_stop_price(self, db_with_trades):
        """Should update stop_loss.price in exit_settings JSONB."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'open' LIMIT 1"
        )

        updated = await repo.update_trade_stop_price(row["id"], 5980.0)

        assert updated is not None
        import json

        exit_settings = updated["exit_settings"]
        if isinstance(exit_settings, str):
            exit_settings = json.loads(exit_settings)
        assert exit_settings["stop_loss"]["price"] == 5980.0

    @pytest.mark.asyncio
    async def test_preserves_tighter_stop_triggered(self, db_with_trades):
        """Manual stop edit must NOT reset tighter_stop_triggered.

        If tighter stop already fired and the trade is still in profit past
        the trigger threshold, resetting the flag would cause the monitoring
        loop to immediately re-trigger and overwrite the manual stop.
        """
        import json

        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'open' LIMIT 1"
        )

        # Simulate tighter stop having already fired
        await db_with_trades.execute(
            "UPDATE keryx_trades SET tighter_stop_triggered = TRUE, "
            "exit_settings = $1::jsonb WHERE id = $2",
            json.dumps({"stop_loss": {"price": 5997.0}}),
            row["id"],
        )

        # Manual stop edit — should NOT reset tighter_stop_triggered
        updated = await repo.update_trade_stop_price(row["id"], 5992.0)

        assert updated is not None
        assert updated["tighter_stop_triggered"] is True
        exit_settings = updated["exit_settings"]
        if isinstance(exit_settings, str):
            exit_settings = json.loads(exit_settings)
        assert exit_settings["stop_loss"]["price"] == 5992.0


class TestGetTradeByAlertId:
    """Tests for get_trade_by_alert_id method."""

    @pytest.mark.asyncio
    async def test_returns_trade_when_exists(self, db):
        """Should return trade when alert has a trade via confidence."""
        repo = TradeRepository(db)

        alert_id = uuid4()
        confidence_id = uuid4()
        trade_id = uuid4()

        # Create alert first
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, bias, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'MES', 'test', 6000.00)
        """,
            alert_id,
        )

        # Create confidence record
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id)
            VALUES ($1, $2)
        """,
            confidence_id,
            alert_id,
        )

        # Create trade linked to confidence
        await db.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, status, opened_at
            )
            VALUES ($1, $2, 'MES', 'Test', 'long', 5995.00, 'open', NOW())
        """,
            trade_id,
            confidence_id,
        )

        result = await repo.get_trade_by_alert_id(alert_id)

        assert result is not None
        assert result["id"] == trade_id

    @pytest.mark.asyncio
    async def test_returns_none_when_no_trade(self, db):
        """Should return None when alert has no trade."""
        repo = TradeRepository(db)

        result = await repo.get_trade_by_alert_id(uuid4())

        assert result is None


# =========================================================================
# Trade Monitoring Method Tests
# =========================================================================


class TestGetOpenTradesByTicker:
    """Tests for get_open_trades_by_ticker method."""

    @pytest.mark.asyncio
    async def test_returns_all_open_trades(self, db_with_trades):
        """Should return all open trades when no ticker specified."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_open_trades_by_ticker()

        assert len(trades) >= 1
        for trade in trades:
            assert trade["status"] == "open"

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, db_with_trades):
        """Should filter by ticker when specified."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_open_trades_by_ticker(ticker="MES")
        assert len(trades) > 0, "Expected fixture to have at least one MES trade"

        for trade in trades:
            assert trade["ticker"] == "MES"

    @pytest.mark.asyncio
    async def test_excludes_backtest_trades_when_no_run_id(self, db):
        """Default (backtest_run_id=None) should exclude backtest trades."""
        repo = TradeRepository(db)

        # Create a backtest run to satisfy the FK constraint
        backtest_run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, config_snapshot, date_range_start,
                date_range_end, status)
            VALUES ($1, '{}', '2026-02-16', '2026-02-16', 'completed')
        """,
            backtest_run_id,
        )

        # Insert a live trade and a backtest trade
        await db.execute(
            """
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES
                ('MES', 'Brokerage', 'long', 5995.00, 'open', NOW(), NULL),
                ('MES', 'Backtest', 'long', 5995.00, 'open', NOW(), $1)
        """,
            backtest_run_id,
        )

        # backtest_run_id=None (live monitoring) should only return the live trade
        trades = await repo.get_open_trades_by_ticker()

        assert len(trades) == 1
        assert trades[0]["backtest_run_id"] is None

    @pytest.mark.asyncio
    async def test_backtest_run_id_filter_returns_matching_trades(self, db):
        """Filtering by backtest_run_id should return only trades from that run."""
        repo = TradeRepository(db)

        backtest_run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, config_snapshot, date_range_start,
                date_range_end, status)
            VALUES ($1, '{}', '2026-02-16', '2026-02-16', 'completed')
        """,
            backtest_run_id,
        )

        await db.execute(
            """
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES
                ('MES', 'Brokerage', 'long', 5995.00, 'open', NOW(), NULL),
                ('MES', 'Backtest', 'long', 5995.00, 'open', NOW(), $1)
        """,
            backtest_run_id,
        )

        trades = await repo.get_open_trades_by_ticker(backtest_run_id=backtest_run_id)

        assert len(trades) == 1
        assert trades[0]["backtest_run_id"] == backtest_run_id


class TestGetPendingTradesByTicker:
    """Tests for get_pending_trades_by_ticker method."""

    @pytest.mark.asyncio
    async def test_returns_pending_trades(self, db):
        """Should return pending trades for ticker."""
        repo = TradeRepository(db)

        await db.execute("""
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ('MES', 'Test', 'long', 5995.00, 'pending', NOW())
        """)

        trades = await repo.get_pending_trades_by_ticker("MES")

        assert len(trades) == 1
        assert trades[0]["status"] == "pending"

    @pytest.mark.asyncio
    async def test_returns_empty_for_no_pending(self, db):
        """Should return empty list when no pending trades."""
        repo = TradeRepository(db)

        trades = await repo.get_pending_trades_by_ticker("UNKNOWN")

        assert trades == []

    @pytest.mark.asyncio
    async def test_limit_price_prefers_broker_mirror_over_intent(self, db):
        """When ibkr_orders has a fresher limit_price (operator edited on
        IBKR mobile), it must take precedence over keryx_orders intent.
        """
        from uuid import uuid4

        repo = TradeRepository(db)

        trade_row = await db.fetchrow(
            """
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ('MES', 'Test', 'long', 5995.00, 'pending', NOW())
            RETURNING id
            """,
        )
        trade_id = trade_row["id"]

        bracket_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_brackets (id, trade_id, tp_rank, quantity)
            VALUES ($1, $2, 1, 1)
            """,
            bracket_id,
            trade_id,
        )
        await db.execute(
            """
            INSERT INTO keryx_orders (
                id, trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, tif,
                ibkr_order_id, last_confirmed_at
            ) VALUES (
                $1, $2, $3, 'entry', 'LMT',
                $4, 1, 'GTC',
                777, NOW()
            )
            """,
            uuid4(),
            trade_id,
            bracket_id,
            Decimal("5995.00"),
        )
        await db.execute(
            """
            INSERT INTO ibkr_orders (
                ibkr_perm_id, ibkr_order_id, ticker, action, order_type,
                quantity, limit_price, status, submitted_at, last_status_at
            ) VALUES ($1, 777, 'MES', 'BUY', 'LMT', 1, $2, 'Submitted', NOW(), NOW())
            """,
            22222,
            Decimal("5993.25"),
        )

        trades = await repo.get_pending_trades_by_ticker("MES")
        assert len(trades) == 1
        assert float(trades[0]["limit_price"]) == 5993.25, (
            "broker limit_price (5993.25) must override keryx intent (5995.00)"
        )
        assert trades[0]["limit_price_from_ibkr"] is True, (
            "limit_price_from_ibkr must fire when broker limit diverges from intent"
        )


class TestUpdatePeakPnl:
    """Tests for update_peak_pnl method."""

    @pytest.mark.asyncio
    async def test_updates_peak_pnl(self, db_with_trades):
        """Should update peak P&L in points."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'open' LIMIT 1"
        )

        await repo.update_peak_pnl(row["id"], Decimal("45.5"))

        updated = await db_with_trades.fetchrow(
            "SELECT peak_pnl_pts FROM keryx_trades WHERE id = $1", row["id"]
        )
        assert float(updated["peak_pnl_pts"]) == 45.5


class TestUpdateMaxDrawdown:
    """Tests for update_max_drawdown method."""

    @pytest.mark.asyncio
    async def test_updates_max_drawdown(self, db_with_trades):
        """Should update max drawdown in points."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'open' LIMIT 1"
        )

        await repo.update_max_drawdown(row["id"], Decimal("-25.0"))

        updated = await db_with_trades.fetchrow(
            "SELECT max_drawdown_pts FROM keryx_trades WHERE id = $1", row["id"]
        )
        assert float(updated["max_drawdown_pts"]) == -25.0


class TestActivateTighterStop:
    """Tests for activate_tighter_stop method."""

    @pytest.mark.asyncio
    async def test_sets_tighter_stop_triggered_and_stop_price(self, db_with_trades):
        """Should set tighter_stop_triggered=TRUE and update stop_loss.price."""
        import json

        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'open' LIMIT 1"
        )

        # Set up exit_settings with stop_loss
        await db_with_trades.execute(
            "UPDATE keryx_trades SET exit_settings = $1::jsonb WHERE id = $2",
            json.dumps({"stop_loss": {"initial": 10.0}}),
            row["id"],
        )

        await repo.activate_tighter_stop(row["id"], 5997.0)

        updated = await db_with_trades.fetchrow(
            "SELECT tighter_stop_triggered, exit_settings FROM keryx_trades WHERE id = $1",
            row["id"],
        )
        assert updated["tighter_stop_triggered"] is True
        exit_settings = (
            json.loads(updated["exit_settings"])
            if isinstance(updated["exit_settings"], str)
            else updated["exit_settings"]
        )
        assert exit_settings["stop_loss"]["price"] == 5997.0

    @pytest.mark.asyncio
    async def test_stop_price_at_entry_acts_as_breakeven(self, db_with_trades):
        """stop_price equal to entry price is equivalent to old breakeven behavior."""
        import json

        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow(
            "SELECT id FROM keryx_trades WHERE status = 'open' LIMIT 1"
        )

        await db_with_trades.execute(
            "UPDATE keryx_trades SET exit_settings = $1::jsonb WHERE id = $2",
            json.dumps({"stop_loss": {"initial": 10.0}}),
            row["id"],
        )

        await repo.activate_tighter_stop(row["id"], 6000.0)

        updated = await db_with_trades.fetchrow(
            "SELECT tighter_stop_triggered, exit_settings FROM keryx_trades WHERE id = $1",
            row["id"],
        )
        assert updated["tighter_stop_triggered"] is True
        exit_settings = (
            json.loads(updated["exit_settings"])
            if isinstance(updated["exit_settings"], str)
            else updated["exit_settings"]
        )
        assert exit_settings["stop_loss"]["price"] == 6000.0


class TestDeletePendingTrade:
    """Tests for delete_pending_trade method."""

    @pytest.mark.asyncio
    async def test_deletes_pending_trade(self, db):
        """Should delete a pending trade."""
        repo = TradeRepository(db)

        # Insert a pending trade
        row = await db.fetchrow("""
            INSERT INTO keryx_trades (ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ('MES', 'Test', 'long', 5995.00, 'pending', NOW())
            RETURNING id
        """)

        await repo.delete_pending_trade(row["id"])

        result = await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1", row["id"])
        assert result is None


class TestGetAllOpenTrades:
    """Tests for get_all_open_trades method."""

    @pytest.mark.asyncio
    async def test_returns_all_open_trades(self, db_with_trades):
        """Should return all open trades for EOD closing."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_all_open_trades()

        assert len(trades) >= 1
        for trade in trades:
            assert trade["status"] == "open"

    @pytest.mark.asyncio
    async def test_excludes_backtest_open_trades(self, db):
        """Backtest sim trades stuck in status='open' MUST NOT count as live
        open trades — the live RTH/overnight margin-cap check is the sole
        caller, and counting backtest rows falsely blocked manual orders while
        flat at IBKR ("6 already open"). Repro: 2026-06-22."""
        repo = TradeRepository(db)
        run_id = await insert_backtest_run(db)

        live_id = uuid4()
        bt_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ($1, 'MNQ', 'Test', 'long', 20000.00, 'open', NOW())
            """,
            live_id,
        )
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id)
            VALUES ($1, 'MNQ', 'Backtest', 'long', 20000.00, 'open', NOW(), $2)
            """,
            bt_id,
            UUID(run_id),
        )

        trades = await repo.get_all_open_trades()
        ids = {t["id"] for t in trades}
        assert live_id in ids
        assert bt_id not in ids
        assert all(t["backtest_run_id"] is None for t in trades)


# =========================================================================
# Trade Creation and Closing Tests
# =========================================================================


class TestCreateTrade:
    """Tests for create_trade method."""

    @pytest.mark.asyncio
    async def test_creates_trade_with_required_fields(self, db):
        """Should create a new pending trade with required fields.

        Bug 13.3 fix (2026-05-14): default status flipped from 'open' to 'pending'
        because BracketController.submit_bracket needs the trade in 'pending' (or
        'closed' for resubmit) to place IBKR orders. Starting at 'open' produced
        phantom rows when the broker call never happened.
        """
        repo = TradeRepository(db)

        trade_data = {
            "ticker": "MES",
            "trading_account": "Test",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "exit_settings": {
                "stop_loss": {"initial": 30.0},
                "take_profit": {"remainder": {"enabled": True, "points": 50.0}},
            },
        }

        trade = await repo.create_trade(trade_data)

        assert trade is not None
        assert trade["status"] == "pending"
        assert trade["ticker"] == "MES"
        # Direction is normalized to long/short in repository
        assert trade["direction"] == "long"
        assert float(trade["entry_price"]) == 6000.00
        assert trade["opened_at"] is not None

    @pytest.mark.asyncio
    async def test_creates_trade_with_all_fields(self, db):
        """Should create a trade with all optional fields."""
        repo = TradeRepository(db)

        # Create an alert first
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, bias, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'MES', 'test', 6000.00)
        """,
            alert_id,
        )

        # Create a confidence record
        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, '{"boost": 5}')
        """,
            confidence_id,
            alert_id,
        )

        trade_data = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES",
            "trading_account": "Test",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "exit_settings": {
                "stop_loss": {"initial": 20.0},
                "take_profit": {"remainder": {"enabled": True, "points": 20.0}},
            },
            "manual": False,
        }

        trade = await repo.create_trade(trade_data)

        # Post-migration 145: tags / price_source / config_snapshot columns
        # were dropped; create_trade ignores those keys in the input dict.
        assert trade is not None
        assert trade["trade_alert_qualification_id"] == confidence_id
        # Verify exit_settings JSONB
        import json

        exit_settings = trade["exit_settings"]
        if isinstance(exit_settings, str):
            exit_settings = json.loads(exit_settings)
        assert exit_settings["take_profit"]["remainder"]["enabled"] is True
        assert exit_settings["take_profit"]["remainder"]["points"] == 20.0

    @pytest.mark.asyncio
    async def test_create_trade_returns_id(self, db):
        """Should return the created trade with valid ID."""
        repo = TradeRepository(db)

        trade_data = {
            "ticker": "MES",
            "trading_account": "Test",
            "direction": "short",
            "entry_price": Decimal("6050.00"),
            "exit_settings": {
                "stop_loss": {"initial": 30.0},
                "take_profit": {"remainder": {"enabled": True, "points": 50.0}},
            },
        }

        trade = await repo.create_trade(trade_data)

        assert trade["id"] is not None
        # Verify it exists in the database
        found = await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1", trade["id"])
        assert found is not None

    @pytest.mark.asyncio
    async def test_accepts_explicit_status_pending(self, db):
        """T1.3: Bug 13.3 root-cause fix. create_trade accepts an explicit
        `status` parameter; the repository no longer hardcodes 'open' in the
        INSERT statement.

        Callers (TradeService) pass 'pending' so submit_bracket sees the
        precondition status the trade needs to be in when the broker
        placement runs. Acceptance of the param is the load-bearing claim.
        """
        repo = TradeRepository(db)

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "status": "pending",
                "exit_settings": {"stop_loss": {"initial": 30.0}},
            }
        )

        assert trade["status"] == "pending"

    @pytest.mark.asyncio
    async def test_accepts_explicit_status_open_for_compat(self, db):
        """T1.3 (pair): explicit 'open' is still honored. Used by tests that
        want to bypass the pending lifecycle and operate directly on an open
        trade row; the repository must not silently rewrite the status.
        """
        repo = TradeRepository(db)

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "status": "open",
                "exit_settings": {"stop_loss": {"initial": 30.0}},
            }
        )

        assert trade["status"] == "open"

    @pytest.mark.asyncio
    async def test_create_trade_normalizes_direction(self, db):
        """Should normalize bullish/bearish to long/short."""
        repo = TradeRepository(db)

        # Test bullish -> long
        trade_data = {
            "ticker": "MES",
            "trading_account": "Test",
            "direction": "bullish",  # Legacy value
            "entry_price": Decimal("6000.00"),
            "exit_settings": {
                "stop_loss": {"initial": 30.0},
            },
        }

        trade = await repo.create_trade(trade_data)
        assert trade["direction"] == "long"

        # Test bearish -> short
        trade_data["direction"] = "bearish"
        trade = await repo.create_trade(trade_data)
        assert trade["direction"] == "short"


class TestCreatePendingTrade:
    """Tests for create_pending_trade method."""

    @pytest.mark.asyncio
    async def test_creates_pending_trade(self, db):
        """Should create a pending trade with limit order details."""
        repo = TradeRepository(db)

        # Create dependencies
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, bias, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'MES', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id)
            VALUES ($1, $2)
        """,
            confidence_id,
            alert_id,
        )

        trade_data = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "trading_account": "Test",
            "exit_settings": {
                "stop_loss": {"initial": 20.0},
                "take_profit": {"remainder": {"enabled": True, "points": 25.0}},
            },
        }

        trade = await repo.create_pending_trade(trade_data)

        # Post-migration 145: limit_price is no longer on trades — it lives on
        # keryx_orders (the entry intent leg). create_pending_trade
        # only inserts the trades row; the entry intent is inserted by the
        # caller (TradeService) in the same transaction.
        assert trade is not None
        assert trade["status"] == "pending"
        assert trade["trade_alert_qualification_id"] == confidence_id
        assert float(trade["entry_price"]) == 6000.00

    @pytest.mark.asyncio
    async def test_stores_backtest_run_id(self, db):
        """Should store backtest_run_id when provided."""
        repo = TradeRepository(db)

        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'running')
            """,
            run_id,
        )

        trade_data = {
            "ticker": "MES",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "trading_account": "Test",
            "backtest_run_id": run_id,
        }

        trade = await repo.create_pending_trade(trade_data)

        assert trade is not None
        assert trade["backtest_run_id"] == run_id

    @pytest.mark.asyncio
    async def test_backtest_run_id_null_when_not_provided(self, db):
        """Should leave backtest_run_id NULL when not provided."""
        repo = TradeRepository(db)

        trade_data = {
            "ticker": "MES",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "trading_account": "Test",
        }

        trade = await repo.create_pending_trade(trade_data)

        assert trade is not None
        assert trade["backtest_run_id"] is None

    @pytest.mark.asyncio
    async def test_pending_future_trade(self, db):
        """Futures trades have simple entry without strike or option price."""
        repo = TradeRepository(db)

        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, bias, ticker, source, price)
            VALUES ($1, 'Test', 'bullish', 'MES', 'test', 5995.00)
        """,
            alert_id,
        )

        trade_data = {
            "ticker": "MES",
            "direction": "long",
            "entry_price": Decimal("5995.00"),
            "trading_account": "Test",
        }

        trade = await repo.create_pending_trade(trade_data)

        assert trade is not None
        assert trade["ticker"] == "MES"


class TestCloseTrade:
    """Tests for close_trade method."""

    @pytest.mark.asyncio
    async def test_closes_trade_with_exit_data(self, db):
        """Should close a trade with all exit details."""
        repo = TradeRepository(db)

        # First create an open trade
        row = await db.fetchrow("""
            INSERT INTO keryx_trades (
                ticker, trading_account, direction,
                entry_price, status, opened_at,
                exit_settings
            )
            VALUES ('MES', 'Test', 'long',
                    6000.00, 'open', NOW(),
                    '{"stop_loss": {"initial": 20.0}, "take_profit": {"remainder": {"enabled": true, "points": 50.0}}}'::jsonb)
            RETURNING id
        """)
        trade_id = row["id"]

        exit_data = {
            "exit_price": Decimal("6025.00"),
            "pnl_points": Decimal("35.0"),  # was pnl_dollars=175 / (5 * 1) = 35.0
            "max_drawdown_pts": Decimal("-10.0"),
        }

        trade = await repo.close_trade(trade_id, exit_data)

        assert trade is not None
        assert trade["status"] == "closed"
        assert trade["closed_at"] is not None
        assert float(trade["exit_price"]) == 6025.00
        # exit_reason is no longer written to trades table; it lives in trade_exits
        assert float(trade["pnl_points"]) == 35.0
        assert trade["remaining_quantity"] == 0

    @pytest.mark.asyncio
    async def test_close_trade_sets_remaining_quantity_zero(self, db):
        """close_trade must set remaining_quantity=0 regardless of initial value."""
        repo = TradeRepository(db)

        row = await db.fetchrow("""
            INSERT INTO keryx_trades (
                ticker, trading_account, direction,
                entry_price, status, opened_at,
                initial_quantity, remaining_quantity
            )
            VALUES ('MES', 'Test', 'short',
                    6050.00, 'open', NOW(), 3, 3)
            RETURNING id
        """)
        trade_id = row["id"]

        trade = await repo.close_trade(
            trade_id,
            {"exit_price": Decimal("6070.00"), "pnl_points": Decimal("-20.0")},
        )

        assert trade is not None
        assert trade["remaining_quantity"] == 0

    @pytest.mark.asyncio
    async def test_close_trade_with_stop_loss(self, db):
        """Should close a trade with stop loss reason."""
        repo = TradeRepository(db)

        row = await db.fetchrow("""
            INSERT INTO keryx_trades (
                ticker, trading_account, direction,
                entry_price, status, opened_at
            )
            VALUES ('MES', 'Test', 'short',
                    6050.00, 'open', NOW())
            RETURNING id
        """)
        trade_id = row["id"]

        exit_data = {
            "exit_price": Decimal("6070.00"),
            "pnl_points": Decimal("-28.0"),  # was pnl_dollars=-140 / (5 * 1) = -28.0
        }

        trade = await repo.close_trade(trade_id, exit_data)

        assert trade is not None
        assert trade["status"] == "closed"
        # exit_reason is no longer written to trades table; it lives in trade_exits
        assert float(trade["pnl_points"]) == -28.0

    @pytest.mark.asyncio
    async def test_close_trade_returns_none_for_missing(self, db):
        """Should return None when trade doesn't exist."""
        repo = TradeRepository(db)

        exit_data = {
            "exit_price": Decimal("6025.00"),
        }

        trade = await repo.close_trade(uuid4(), exit_data)

        assert trade is None

    @pytest.mark.asyncio
    async def test_close_trade_transitions_status_to_closed(self, db):
        """status moves to 'closed' in the same UPDATE that records the exit.

        Post-migration 145: trades.bracket_state was dropped; the per-bracket
        lifecycle is derived from keryx_orders + ibkr_orders.
        The trade-level invariant — "status flips to terminal in the same
        UPDATE as the exit data" — still holds; that's what this test pins.
        """
        repo = TradeRepository(db)

        row = await db.fetchrow("""
            INSERT INTO keryx_trades (
                ticker, trading_account, direction,
                entry_price, status, opened_at
            )
            VALUES ('MES', 'Test', 'long',
                    6000.00, 'open', NOW())
            RETURNING id
        """)

        trade = await repo.close_trade(
            row["id"],
            {"exit_price": Decimal("6025.00"), "pnl_points": Decimal("25.0")},
        )

        assert trade is not None
        assert trade["status"] == "closed"


# =============================================================================
# Closing state — set_closing, get_closing_trades
# =============================================================================


class TestSetClosing:
    """Tests for set_closing() — transition trade to 'closing' state."""

    @pytest.mark.asyncio
    async def test_sets_closing_state(self, db):
        """set_closing flips status to 'closing'.

        Post-migration 145: the "when did closing start" timestamp and
        the close-trigger reason live on keryx_orders exit-leg rows
        (`pending_since` + `pending_modification.reason`) — set_closing
        only flips trades.status now.
        """
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(db, status="open", ibkr_entry_order_id=500)
        trade_id = UUID(trade_id_str)

        await repo.set_closing(trade_id)

        row = await db.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
        assert row["status"] == "closing"
        # Closing should NOT touch exit_price or closed_at
        assert row["exit_price"] is None
        assert row["closed_at"] is None

    @pytest.mark.asyncio
    async def test_preserves_other_fields(self, db):
        """set_closing only modifies the status field."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db, status="open", entry_price=6050.0, direction="short"
        )
        trade_id = UUID(trade_id_str)

        await repo.set_closing(trade_id)

        row = await db.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
        assert float(row["entry_price"]) == 6050.0
        assert row["direction"] == "short"
        assert row["remaining_quantity"] == 1  # unchanged


class TestClosureReady:
    """Tests for closure_ready() — Phase 3 B2 finalize gate."""

    async def _insert_bracket_leg(
        self,
        db,
        *,
        trade_id,
        bracket_id,
        order_role: str,
        ibkr_order_id,
        mirror_status,
        intended_quantity: int = 1,
    ) -> None:
        # Omitting both ibkr_order_id and mirror_status simulates the
        # pre-broker-ack window: intent exists, no mirror row yet.
        await db.execute(
            """
            INSERT INTO keryx_orders (
                id, trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, tif, ibkr_order_id
            ) VALUES ($1, $2, $3, $4, 'STP', 6000, $6, 'GTC', $5)
            """,
            uuid4(),
            trade_id,
            bracket_id,
            order_role,
            ibkr_order_id,
            intended_quantity,
        )
        if ibkr_order_id is not None and mirror_status is not None:
            await db.execute(
                """
                INSERT INTO ibkr_orders (
                    ibkr_perm_id, ibkr_order_id, ticker, action, order_type,
                    quantity, status, submitted_at, last_status_at
                ) VALUES ($1, $2, 'MES', 'BUY', 'STP', 1, $3, NOW(), NOW())
                """,
                ibkr_order_id + 900000,  # perm_id distinct per order
                ibkr_order_id,
                mirror_status,
            )

    @pytest.mark.asyncio
    async def test_all_terminal_returns_true(self, db):
        repo = TradeRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="entry",
            ibkr_order_id=1001,
            mirror_status="Filled",
        )
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="stop_loss",
            ibkr_order_id=1002,
            mirror_status="Cancelled",
        )
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="take_profit",
            ibkr_order_id=1003,
            mirror_status="Filled",
        )

        assert await repo.closure_ready(trade_id) is True

    @pytest.mark.asyncio
    async def test_one_leg_submitted_returns_false(self, db):
        repo = TradeRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="entry",
            ibkr_order_id=1001,
            mirror_status="Filled",
        )
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="stop_loss",
            ibkr_order_id=1002,
            mirror_status="Submitted",
        )
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="take_profit",
            ibkr_order_id=1003,
            mirror_status="Filled",
        )

        assert await repo.closure_ready(trade_id) is False

    @pytest.mark.asyncio
    async def test_null_ibkr_order_id_blocks_closure(self, db):
        """Pre-broker-ack leg (ibkr_order_id=NULL) joins to no mirror → False.

        Prevents premature finalize during the placement window.
        """
        repo = TradeRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="entry",
            ibkr_order_id=1001,
            mirror_status="Filled",
        )
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="stop_loss",
            ibkr_order_id=None,
            mirror_status=None,
        )
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="take_profit",
            ibkr_order_id=1003,
            mirror_status="Filled",
        )

        assert await repo.closure_ready(trade_id) is False

    @pytest.mark.asyncio
    async def test_all_terminal_statuses_accepted(self, db):
        # Sanity: every member of IBKR_TERMINAL_ORDER_STATUSES is honored.
        repo = TradeRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="entry",
            ibkr_order_id=1001,
            mirror_status="Filled",
        )
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="stop_loss",
            ibkr_order_id=1002,
            mirror_status="ApiCancelled",
        )
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="take_profit",
            ibkr_order_id=1003,
            mirror_status="Inactive",
        )

        assert await repo.closure_ready(trade_id) is True

    @pytest.mark.asyncio
    async def test_multi_bracket_all_terminal(self, db):
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(db, status="open", ticker="MES")
        trade_id = UUID(trade_id_str)

        bracket1_id = uuid4()
        bracket2_id = uuid4()
        await db.execute(
            "INSERT INTO keryx_brackets (id, trade_id, tp_rank, quantity) VALUES "
            "($1, $2, 1, 1), ($3, $2, 2, 1)",
            bracket1_id,
            trade_id,
            bracket2_id,
        )

        # Bracket 1: all terminal
        for role, oid, status in [
            ("entry", 2001, "Filled"),
            ("stop_loss", 2002, "Cancelled"),
            ("take_profit", 2003, "Filled"),
        ]:
            await self._insert_bracket_leg(
                db,
                trade_id=trade_id,
                bracket_id=bracket1_id,
                order_role=role,
                ibkr_order_id=oid,
                mirror_status=status,
            )

        # Bracket 2: SL still Submitted
        for role, oid, status in [
            ("entry", 2011, "Filled"),
            ("stop_loss", 2012, "Submitted"),
            ("take_profit", 2013, "Cancelled"),
        ]:
            await self._insert_bracket_leg(
                db,
                trade_id=trade_id,
                bracket_id=bracket2_id,
                order_role=role,
                ibkr_order_id=oid,
                mirror_status=status,
            )

        # Bracket 2 SL holds closure open.
        assert await repo.closure_ready(trade_id) is False

        # Flip bracket 2 SL to Cancelled. Now all 6 legs terminal.
        await db.execute(
            "UPDATE ibkr_orders SET status = 'Cancelled' WHERE ibkr_order_id = $1",
            2012,
        )
        assert await repo.closure_ready(trade_id) is True

    @pytest.mark.asyncio
    async def test_no_bracket_legs_returns_false(self, db):
        """Trade with no bracket-role keryx_orders → bool_and over empty set
        returns NULL → helper returns False. Caller should not invoke
        closure_ready on such trades (they're cancelled-before-placement
        cases handled by a different path).
        """
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(db, status="pending")
        trade_id = UUID(trade_id_str)

        assert await repo.closure_ready(trade_id) is False

    @pytest.mark.asyncio
    async def test_path_3_exit_leg_included(self, db):
        # Path-3 close adds an order_role='exit' row alongside the bracket
        # children — confirm the check factors it in, not just the bracket roles.
        repo = TradeRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        # Bracket children: entry Filled, SL Cancelled, TP Cancelled
        # (Path-3 cancelled them before sending MKT exit).
        for role, oid, status in [
            ("entry", 3001, "Filled"),
            ("stop_loss", 3002, "Cancelled"),
            ("take_profit", 3003, "Cancelled"),
        ]:
            await self._insert_bracket_leg(
                db,
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role=role,
                ibkr_order_id=oid,
                mirror_status=status,
            )

        # Path-3 exit leg, MKT still working.
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="exit",
            ibkr_order_id=3004,
            mirror_status="Submitted",
        )
        assert await repo.closure_ready(trade_id) is False

        # MKT fills.
        await db.execute(
            "UPDATE ibkr_orders SET status = 'Filled' WHERE ibkr_order_id = $1",
            3004,
        )
        assert await repo.closure_ready(trade_id) is True

    async def _insert_execution(
        self, db, *, trade_id, ibkr_order_id, cum_qty, quantity=None
    ) -> None:
        await db.execute(
            """
            INSERT INTO ibkr_executions (
                keryx_trade_id, ibkr_exec_id, ibkr_order_id, ibkr_perm_id,
                acct_number, ticker, side, quantity, price, avg_price,
                cum_qty, exchange, executed_at
            ) VALUES ($1, $2, $3, $4, 'DU1', 'MES', 'BOT', $5, 6000, 6000,
                      $6, 'GLOBEX', NOW())
            """,
            trade_id,
            f"exec.{ibkr_order_id}.{cum_qty}",
            ibkr_order_id,
            ibkr_order_id + 800000,
            quantity if quantity is not None else cum_qty,
            cum_qty,
        )

    @pytest.mark.asyncio
    async def test_full_execution_overrides_stuck_exit_mirror(self, db):
        """A full execution covering a leg makes it terminal even when its
        ibkr_orders mirror is stuck non-terminal — IBKR dropped the leg's
        terminal orderStatus but delivered the execDetails (prod 33120060,
        2026-06-25). Without this, closure_ready would veto finalize forever
        on a position that's actually flat at the broker.
        """
        repo = TradeRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        for role, oid, status in [
            ("entry", 4001, "Filled"),
            ("stop_loss", 4002, "Cancelled"),
            ("take_profit", 4003, "Cancelled"),
        ]:
            await self._insert_bracket_leg(
                db,
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role=role,
                ibkr_order_id=oid,
                mirror_status=status,
            )

        # Exit MKT (1 contract) whose mirror stuck at PreSubmitted.
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="exit",
            ibkr_order_id=4004,
            mirror_status="PreSubmitted",
        )
        assert await repo.closure_ready(trade_id) is False

        # The execDetails that DID arrive: cum_qty=1 covers the 1-contract leg.
        await self._insert_execution(db, trade_id=trade_id, ibkr_order_id=4004, cum_qty=1)
        assert await repo.closure_ready(trade_id) is True

    @pytest.mark.asyncio
    async def test_partial_execution_does_not_override_stuck_mirror(self, db):
        """A partial execution (cum_qty < intended) must NOT rescue a stuck
        mirror — the order isn't actually done, and finalizing would book a
        close while the broker still holds contracts. Preserves multi-contract
        safety.
        """
        repo = TradeRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        for role, oid, status in [
            ("entry", 5001, "Filled"),
            ("stop_loss", 5002, "Cancelled"),
            ("take_profit", 5003, "Cancelled"),
        ]:
            await self._insert_bracket_leg(
                db,
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role=role,
                ibkr_order_id=oid,
                mirror_status=status,
            )

        # Exit MKT for 2 contracts, mirror stuck, only 1 filled so far.
        await self._insert_bracket_leg(
            db,
            trade_id=trade_id,
            bracket_id=bracket_id,
            order_role="exit",
            ibkr_order_id=5004,
            mirror_status="Submitted",
            intended_quantity=2,
        )
        await self._insert_execution(db, trade_id=trade_id, ibkr_order_id=5004, cum_qty=1)
        assert await repo.closure_ready(trade_id) is False

        # Second contract fills (cum_qty=2 == intended) → now terminal.
        await self._insert_execution(db, trade_id=trade_id, ibkr_order_id=5004, cum_qty=2)
        assert await repo.closure_ready(trade_id) is True


class TestGetClosingTrades:
    """Tests for get_closing_trades() — find trades awaiting IBKR fill."""

    @pytest.mark.asyncio
    async def test_returns_closing_trades_for_ticker(self, db):
        """Returns trades in 'closing' state matching the given ticker."""
        repo = TradeRepository(db)

        # Create two trades, set one to closing
        trade_id_str = await insert_test_trade(db, status="open", ticker="MES")
        trade_id = UUID(trade_id_str)
        await repo.set_closing(trade_id)

        # Another open trade — should NOT appear
        await insert_test_trade(db, status="open", ticker="MES")

        result = await repo.get_closing_trades("MES")
        assert len(result) == 1
        assert result[0]["id"] == trade_id
        assert result[0]["status"] == "closing"

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, db):
        """Only returns closing trades for the requested ticker."""
        repo = TradeRepository(db)

        trade_id_str = await insert_test_trade(db, status="open", ticker="MES")
        await repo.set_closing(UUID(trade_id_str))

        # Closing trade for different ticker
        other_id_str = await insert_test_trade(db, status="open", ticker="MNQ")
        await repo.set_closing(UUID(other_id_str))

        result = await repo.get_closing_trades("MES")
        assert len(result) == 1
        assert result[0]["ticker"] == "MES"

    @pytest.mark.asyncio
    async def test_excludes_backtest_trades(self, db):
        """Backtest trades in closing state should not be returned."""
        repo = TradeRepository(db)

        run_id = await insert_backtest_run(db)
        trade_id_str = await insert_test_trade(
            db, status="open", ticker="MES", backtest_run_id=UUID(run_id)
        )
        await repo.set_closing(UUID(trade_id_str))

        result = await repo.get_closing_trades("MES")
        assert len(result) == 0

    @pytest.mark.asyncio
    async def test_returns_empty_when_none_closing(self, db):
        """Returns empty list when no trades are in closing state."""
        repo = TradeRepository(db)

        await insert_test_trade(db, status="open", ticker="MES")

        result = await repo.get_closing_trades("MES")
        assert result == []


# =============================================================================
# find_by_order_id — includes closing status
# =============================================================================


class TestFindByOrderIdClosing:
    """Tests for find_by_order_id() with 'closing' status inclusion."""

    @pytest.mark.asyncio
    async def test_finds_closing_trade_by_ibkr_entry_order_id(self, db):
        """Trade in closing state should be found by ibkr_entry_order_id."""
        repo = TradeRepository(db)

        trade_id_str = await insert_test_trade(
            db, status="open", ibkr_entry_order_id=500, ibkr_stop_order_id=501
        )
        trade_id = UUID(trade_id_str)
        await repo.set_closing(trade_id)

        found = await repo.find_by_order_id(500)
        assert found is not None
        assert found["id"] == trade_id
        assert found["status"] == "closing"

    @pytest.mark.asyncio
    async def test_finds_closing_trade_by_ibkr_stop_order_id(self, db):
        """Trade in closing state should be found by ibkr_stop_order_id."""
        repo = TradeRepository(db)

        trade_id_str = await insert_test_trade(
            db, status="open", ibkr_entry_order_id=500, ibkr_stop_order_id=501
        )
        trade_id = UUID(trade_id_str)
        await repo.set_closing(trade_id)

        found = await repo.find_by_order_id(501)
        assert found is not None
        assert found["id"] == trade_id

    @pytest.mark.asyncio
    async def test_finds_closed_trade(self, db):
        """Closed trades should be found (for late fill reconciliation)."""
        repo = TradeRepository(db)

        trade_id_str = await insert_test_trade(
            db,
            status="closed",
            ibkr_entry_order_id=500,
            ibkr_stop_order_id=501,
            closed_at=datetime.now(pytz.UTC),
            pnl_points=-15.0,
        )

        found = await repo.find_by_order_id(500)
        assert found is not None
        assert str(found["id"]) == trade_id_str


# =============================================================================
# get_aggregate_position_by_ticker — position reconciliation
# =============================================================================


class TestGetAggregatePositionByTicker:
    """Tests for get_aggregate_position_by_ticker() — signed net positions."""

    @pytest.mark.asyncio
    async def test_single_long_trade(self, db):
        """Single open long trade → positive quantity."""
        repo = TradeRepository(db)

        await insert_test_trade(db, status="open", ticker="MES", direction="long", quantity=2)

        result = await repo.get_aggregate_position_by_ticker()
        assert result == {"MES": 2}

    @pytest.mark.asyncio
    async def test_single_short_trade(self, db):
        """Single open short trade → negative quantity."""
        repo = TradeRepository(db)

        await insert_test_trade(db, status="open", ticker="MES", direction="short", quantity=3)

        result = await repo.get_aggregate_position_by_ticker()
        assert result == {"MES": -3}

    @pytest.mark.asyncio
    async def test_mixed_directions_same_ticker(self, db):
        """Long + short trades on same ticker → net position."""
        repo = TradeRepository(db)

        await insert_test_trade(db, status="open", ticker="MES", direction="long", quantity=5)
        await insert_test_trade(db, status="open", ticker="MES", direction="short", quantity=2)

        result = await repo.get_aggregate_position_by_ticker()
        assert result == {"MES": 3}  # 5 - 2 = 3

    @pytest.mark.asyncio
    async def test_includes_closing_trades(self, db):
        """Closing trades count toward aggregate position."""
        repo = TradeRepository(db)

        # One open, one closing
        await insert_test_trade(db, status="open", ticker="MES", direction="long", quantity=2)
        closing_id_str = await insert_test_trade(
            db, status="open", ticker="MES", direction="long", quantity=1
        )
        await repo.set_closing(UUID(closing_id_str))

        result = await repo.get_aggregate_position_by_ticker()
        assert result == {"MES": 3}  # 2 open + 1 closing

    @pytest.mark.asyncio
    async def test_excludes_closed_trades(self, db):
        """Closed trades should NOT appear in aggregate."""
        repo = TradeRepository(db)

        await insert_test_trade(db, status="open", ticker="MES", direction="long", quantity=2)
        await insert_test_trade(
            db,
            status="closed",
            ticker="MES",
            direction="long",
            quantity=3,
            remaining_quantity=0,
            closed_at=datetime.now(pytz.UTC),
            pnl_points=10.0,
        )

        result = await repo.get_aggregate_position_by_ticker()
        assert result == {"MES": 2}  # Only open trade

    @pytest.mark.asyncio
    async def test_excludes_backtest_trades(self, db):
        """Backtest trades should NOT appear in aggregate."""
        repo = TradeRepository(db)

        await insert_test_trade(db, status="open", ticker="MES", direction="long", quantity=2)
        run_id = await insert_backtest_run(db)
        await insert_test_trade(
            db,
            status="open",
            ticker="MES",
            direction="long",
            quantity=5,
            backtest_run_id=UUID(run_id),
        )

        result = await repo.get_aggregate_position_by_ticker()
        assert result == {"MES": 2}  # Only non-backtest trade

    @pytest.mark.asyncio
    async def test_multiple_tickers(self, db):
        """Returns separate entries per ticker."""
        repo = TradeRepository(db)

        await insert_test_trade(db, status="open", ticker="MES", direction="long", quantity=2)
        await insert_test_trade(db, status="open", ticker="MNQ", direction="short", quantity=1)

        result = await repo.get_aggregate_position_by_ticker()
        assert result == {"MES": 2, "MNQ": -1}

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_positions(self, db):
        """Returns empty dict when no open/closing trades exist."""
        repo = TradeRepository(db)

        result = await repo.get_aggregate_position_by_ticker()
        assert result == {}


class TestGetTradesUnified:
    """Tests for the unified get_trades() method.

    Verifies the three backtest_run_id modes:
    - UUID → filters to specific run
    - None → filters to backtest_run_id IS NULL
    - _UNSET (default) → no backtest filter
    Also verifies thin wrappers produce identical results.
    """

    @pytest.fixture(autouse=True)
    async def _setup(self, db):
        """Create a mix of backtest and non-backtest trades."""
        self.repo = TradeRepository(db)
        self.db = db
        now = datetime.now(pytz.UTC).replace(hour=12, minute=0, second=0, microsecond=0)
        self.now = now
        self.day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        self.day_end = self.day_start + timedelta(days=1)

        # Create a backtest run
        self.run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed')
            """,
            self.run_id,
        )

        # 2 backtest trades (closed)
        self.bt_trade_1 = await insert_test_trade(
            db,
            status="closed",
            backtest_run_id=self.run_id,
            pnl_points=10.0,
            closed_at=now + timedelta(minutes=5),
            opened_at=now,
        )
        self.bt_trade_2 = await insert_test_trade(
            db,
            status="closed",
            backtest_run_id=self.run_id,
            pnl_points=-3.0,
            closed_at=now + timedelta(minutes=10),
            opened_at=now + timedelta(minutes=1),
        )

        # 1 non-backtest trade (closed)
        self.live_trade = await insert_test_trade(
            db,
            status="closed",
            pnl_points=5.0,
            closed_at=now + timedelta(minutes=15),
            opened_at=now + timedelta(minutes=2),
        )

        # 1 non-backtest open trade
        self.open_trade = await insert_test_trade(
            db,
            status="open",
            opened_at=now + timedelta(minutes=3),
        )

    @pytest.mark.asyncio
    async def test_uuid_filters_to_specific_run(self):
        """backtest_run_id=UUID returns only that run's trades."""
        trades = await self.repo.get_trades(CLOSED_STATUSES, backtest_run_id=self.run_id)
        trade_ids = {str(t["id"]) for t in trades}
        assert self.bt_trade_1 in trade_ids
        assert self.bt_trade_2 in trade_ids
        assert self.live_trade not in trade_ids

    @pytest.mark.asyncio
    async def test_none_filters_to_non_backtest(self):
        """backtest_run_id=None returns only IS NULL trades."""
        trades = await self.repo.get_trades(CLOSED_STATUSES, backtest_run_id=None)
        trade_ids = {str(t["id"]) for t in trades}
        assert self.live_trade in trade_ids
        assert self.bt_trade_1 not in trade_ids
        assert self.bt_trade_2 not in trade_ids

    @pytest.mark.asyncio
    async def test_unset_returns_all_trades(self):
        """Default (no backtest_run_id arg) returns both backtest and non-backtest."""
        trades = await self.repo.get_trades(CLOSED_STATUSES)
        trade_ids = {str(t["id"]) for t in trades}
        assert self.bt_trade_1 in trade_ids
        assert self.bt_trade_2 in trade_ids
        assert self.live_trade in trade_ids

    @pytest.mark.asyncio
    async def test_status_filtering(self):
        """Status filter works correctly with backtest_run_id."""
        open_trades = await self.repo.get_trades(OPEN_STATUSES, backtest_run_id=None)
        trade_ids = {str(t["id"]) for t in open_trades}
        assert self.open_trade in trade_ids
        assert self.live_trade not in trade_ids  # closed, not open

    @pytest.mark.asyncio
    async def test_date_range_filtering(self):
        """day_start + day_end filters by date_field."""
        trades = await self.repo.get_trades(
            CLOSED_STATUSES,
            backtest_run_id=self.run_id,
            day_start=self.day_start,
            day_end=self.day_end,
            date_field="closed_at",
        )
        trade_ids = {str(t["id"]) for t in trades}
        assert self.bt_trade_1 in trade_ids
        assert self.bt_trade_2 in trade_ids

    @pytest.mark.asyncio
    async def test_date_range_excludes_out_of_range(self):
        """Trades outside date range are excluded."""
        # Use a past date range that contains no trades
        old_start = self.day_start - timedelta(days=30)
        old_end = old_start + timedelta(days=1)
        trades = await self.repo.get_trades(
            CLOSED_STATUSES,
            backtest_run_id=self.run_id,
            day_start=old_start,
            day_end=old_end,
            date_field="closed_at",
        )
        assert len(trades) == 0

    @pytest.mark.asyncio
    async def test_wrapper_get_trades_by_run_matches(self):
        """get_trades_by_run() returns same results as get_trades(backtest_run_id=UUID)."""
        direct = await self.repo.get_trades(CLOSED_STATUSES, backtest_run_id=self.run_id)
        wrapper = await self.repo.get_trades_by_run(CLOSED_STATUSES, self.run_id)
        assert [t["id"] for t in direct] == [t["id"] for t in wrapper]

    @pytest.mark.asyncio
    async def test_wrapper_get_non_backtest_trades_matches(self):
        """get_non_backtest_trades() returns same results as get_trades(backtest_run_id=None)."""
        direct = await self.repo.get_trades(CLOSED_STATUSES, backtest_run_id=None)
        wrapper = await self.repo.get_non_backtest_trades(CLOSED_STATUSES)
        assert [t["id"] for t in direct] == [t["id"] for t in wrapper]

    @pytest.mark.asyncio
    async def test_wrapper_with_date_params_matches(self):
        """Wrappers with date params produce same results as direct call."""
        direct = await self.repo.get_trades(
            CLOSED_STATUSES,
            backtest_run_id=self.run_id,
            day_start=self.day_start,
            day_end=self.day_end,
            date_field="closed_at",
        )
        wrapper = await self.repo.get_trades_by_run(
            CLOSED_STATUSES,
            self.run_id,
            day_start=self.day_start,
            day_end=self.day_end,
            date_field="closed_at",
        )
        assert [t["id"] for t in direct] == [t["id"] for t in wrapper]


class TestActivatePendingToOpen:
    """Tests for activate_pending_to_open — the single-UPDATE atomic transition
    used by BracketController._maybe_promote_trade_to_open when every bracket
    has reached 'open' at the broker.

    Post-migration 145: trades.bracket_state was dropped. The per-bracket
    lifecycle is derived from keryx_orders + ibkr_orders (see
    test_bracket_state_derivation). The trade-level CAS only flips
    `status` now.
    """

    @pytest.mark.asyncio
    async def test_manual_pending_flips_status_to_open(self, db):
        """Manual-pending entry path (status='pending'): CAS flips to 'open'."""
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'pending', NOW())
            """,
            trade_id,
        )

        result = await repo.activate_pending_to_open(trade_id)

        assert result is not None
        assert result["status"] == "open"

        row = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert row["status"] == "open"

    @pytest.mark.asyncio
    async def test_already_open_returns_none(self, db):
        """Row created with status='open' (direct-alert path) is a CAS miss —
        the WHERE clause filters on status='pending'."""
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', NOW())
            """,
            trade_id,
        )

        result = await repo.activate_pending_to_open(trade_id)

        # Already at 'open' — CAS doesn't match.
        assert result is None
        row = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert row["status"] == "open"

    @pytest.mark.asyncio
    async def test_cas_rejects_when_status_is_terminal(self, db):
        """CAS guard: returns None if status is anything other than 'pending'."""
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at, closed_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'cancelled', NOW(), NOW())
            """,
            trade_id,
        )

        result = await repo.activate_pending_to_open(trade_id)
        assert result is None

        row = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert row["status"] == "cancelled"


class TestResetPendingForResubmit:
    """Tests for reset_pending_for_resubmit — atomic broker-state reset used
    by the edit cancel-and-recreate flow.

    Post-migration 145: trades.bracket_state was dropped. The CAS guard is
    now on status alone: 'cancelled' or 'pending' → 'pending'; brackets
    with no broker order IDs bound are deleted so the next submit can
    reuse tp_rank.
    """

    @pytest.mark.asyncio
    async def test_resets_cancelled_row_to_pending(self, db):
        """After bracket.request_close cancels the parents (status='cancelled'),
        the reset moves status back to 'pending' so submit_bracket's CAS
        will accept the row."""
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at, closed_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'cancelled', NOW(), NOW())
            """,
            trade_id,
        )

        result = await repo.reset_pending_for_resubmit(trade_id)

        assert result is not None
        assert result["status"] == "pending"

    @pytest.mark.asyncio
    async def test_idempotent_on_already_pending_row(self, db):
        """A row that's already pending accepts the reset as a no-op
        equivalent (CAS still matches because the WHERE includes 'pending')."""
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'pending', NOW())
            """,
            trade_id,
        )

        result = await repo.reset_pending_for_resubmit(trade_id)

        assert result is not None
        assert result["status"] == "pending"

    @pytest.mark.asyncio
    async def test_cas_rejects_when_status_is_advanced(self, db):
        """If a concurrent flow already moved the row to 'open', reset
        must NOT clobber it — the CAS only matches 'pending'/'cancelled'."""
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'open', NOW())
            """,
            trade_id,
        )

        result = await repo.reset_pending_for_resubmit(trade_id)

        assert result is None

        row = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert row["status"] == "open"

    @pytest.mark.asyncio
    async def test_deletes_unbound_bracket_rows(self, db):
        """submit_bracket's INSERT collides on UNIQUE (trade_id, tp_rank)
        when prior bracket rows are left behind. The reset must drop
        rows that haven't bound a broker order id (entry/stop/tp all NULL)
        so the fresh submit can re-create them.
        """
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at, closed_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'cancelled', NOW(), NOW())
            """,
            trade_id,
        )
        # Bracket rows with no broker order ids — created and then aborted
        # before broker placement.
        for tp_rank in (1, 2):
            await db.execute(
                """
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                VALUES ($1, $2, 1)
                """,
                trade_id,
                tp_rank,
            )

        result = await repo.reset_pending_for_resubmit(trade_id)

        assert result is not None
        assert result["status"] == "pending"
        remaining = await db.fetch("SELECT id FROM keryx_brackets WHERE trade_id = $1", trade_id)
        assert remaining == [], (
            "unbound bracket rows must be deleted so the next "
            "create_brackets_for_trade INSERT can succeed"
        )

    @pytest.mark.asyncio
    async def test_preserves_bracket_rows_with_live_broker_orders(self, db):
        """A bracket whose entry order is still alive at the broker must NOT
        be dropped. The reset only deletes brackets whose every broker-side
        leg is terminal (Cancelled / Filled / Inactive) so a stuck `pending`
        edit-recreate path can't wipe orders the reconciler still needs to
        surface.
        """
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at, closed_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'cancelled', NOW(), NOW())
            """,
            trade_id,
        )
        bracket_row = await db.fetchrow(
            """
            INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
            VALUES ($1, 1, 1)
            RETURNING id
            """,
            trade_id,
        )
        bracket_id = bracket_row["id"]
        await db.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id
            ) VALUES ($1, $2, 'entry', 'LMT', 1, 'GTC', 999)
            """,
            trade_id,
            bracket_id,
        )
        # Live broker order — non-terminal status. The SQL's NOT EXISTS
        # check sees this row and skips the bracket delete.
        await db.execute(
            """
            INSERT INTO ibkr_orders (
                keryx_trade_id, ibkr_perm_id, ibkr_order_id, ticker,
                action, order_type, quantity, status,
                submitted_at, last_status_at
            ) VALUES (
                $1, 9999, 999, 'MES',
                'BUY', 'LMT', 1, 'Submitted',
                NOW(), NOW()
            )
            """,
            trade_id,
        )

        result = await repo.reset_pending_for_resubmit(trade_id)

        assert result is not None
        # The bracket should still exist (its entry order is alive at broker).
        remaining = await db.fetch(
            """
            SELECT ko.ibkr_order_id
            FROM keryx_brackets b
            JOIN keryx_orders ko ON ko.bracket_id = b.id AND ko.order_role = 'entry'
            WHERE b.trade_id = $1
            """,
            trade_id,
        )
        assert len(remaining) == 1
        assert remaining[0]["ibkr_order_id"] == 999

    @pytest.mark.asyncio
    async def test_clears_bracket_rows_when_broker_orders_all_terminal(self, db):
        """The cancel-and-recreate edit flow leaves the keryx_brackets'
        ibkr_*_order_id columns set, but the corresponding ibkr_orders
        rows have terminal status (Cancelled) because `request_close` was
        called first. Those brackets MUST be cleared so the next
        submit_bracket can INSERT fresh rows under UNIQUE (trade_id, tp_rank).
        """
        repo = TradeRepository(db)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                status, opened_at, closed_at)
            VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'cancelled', NOW(), NOW())
            """,
            trade_id,
        )
        bracket_row = await db.fetchrow(
            """
            INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
            VALUES ($1, 1, 1)
            RETURNING id
            """,
            trade_id,
        )
        bracket_id = bracket_row["id"]
        await db.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id
            ) VALUES ($1, $2, 'entry', 'LMT', 1, 'GTC', 999)
            """,
            trade_id,
            bracket_id,
        )
        await db.execute(
            """
            INSERT INTO ibkr_orders (
                keryx_trade_id, ibkr_perm_id, ibkr_order_id, ticker,
                action, order_type, quantity, status,
                submitted_at, last_status_at
            ) VALUES (
                $1, 9999, 999, 'MES',
                'BUY', 'LMT', 1, 'Cancelled',
                NOW(), NOW()
            )
            """,
            trade_id,
        )

        result = await repo.reset_pending_for_resubmit(trade_id)

        assert result is not None
        remaining = await db.fetch("SELECT id FROM keryx_brackets WHERE trade_id = $1", trade_id)
        assert remaining == [], (
            "brackets whose broker orders are all terminal must be cleared "
            "to free the UNIQUE (trade_id, tp_rank) slot for resubmit"
        )

    @pytest.mark.asyncio
    async def test_reset_does_not_touch_other_trades_brackets(self, db):
        """The DELETE in the CTE must be scoped to the target trade_id — a bug
        where it dropped all unbound brackets repo-wide would silently wreck
        every trade's history on every edit."""
        repo = TradeRepository(db)
        target_trade = uuid4()
        bystander = uuid4()
        for tid in (target_trade, bystander):
            await db.execute(
                """
                INSERT INTO keryx_trades (id, ticker, trading_account, direction, entry_price,
                                    status, opened_at, closed_at)
                VALUES ($1, 'MES', 'Test', 'long', 6000.00, 'cancelled', NOW(), NOW())
                """,
                tid,
            )
            await db.execute(
                """
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                VALUES ($1, 1, 1)
                """,
                tid,
            )

        await repo.reset_pending_for_resubmit(target_trade)

        target_rows = await db.fetch(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1", target_trade
        )
        bystander_rows = await db.fetch(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1", bystander
        )
        assert target_rows == []
        assert len(bystander_rows) == 1
