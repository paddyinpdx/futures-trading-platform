"""
Unit tests for trade_exits repository methods.

Uses testcontainers for real database testing:
- create_partial_exit (atomic in-SQL sequence + retry on UniqueViolation)
- decrement_remaining_quantity (atomic decrement, race-safe)
- activate_tighter_stop
- get_exits_for_trade
- get_trades_with_remaining_quantity
"""

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pytest
import pytz

from repositories.trades import TradeRepository, PartialExitInput


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def trade_repo(db):
    """Create TradeRepository with test database connection."""
    return TradeRepository(db)


@pytest.fixture
async def sample_trade(db):
    """Create a sample trade for testing."""
    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account, status,
            initial_quantity, remaining_quantity, tighter_stop_triggered,
            manual, opened_at
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
        """,
        trade_id,
        "MES",
        "long",
        Decimal("6000.00"),
        "Paper",
        "open",
        10,  # initial_quantity
        10,  # remaining_quantity
        False,  # tighter_stop_triggered
        True,  # manual
        datetime.now(pytz.UTC),
    )
    return trade_id


@pytest.fixture
async def sample_trade_with_partial_exits(db, sample_trade):
    """Trade with existing partial exits."""
    # Add two partial exits
    await db.execute(
        """
        INSERT INTO trade_exits (
            trade_id, exit_sequence, quantity, exit_price,
            exit_reason, pnl_points, closed_at
        ) VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        sample_trade,
        1,
        3,
        Decimal("6010.00"),
        "tp:remainder",
        Decimal("10.00"),
        datetime.now(pytz.UTC),
    )
    await db.execute(
        """
        INSERT INTO trade_exits (
            trade_id, exit_sequence, quantity, exit_price,
            exit_reason, pnl_points, closed_at
        ) VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        sample_trade,
        2,
        3,
        Decimal("6020.00"),
        "tp:remainder",
        Decimal("20.00"),
        datetime.now(pytz.UTC),
    )
    # Update remaining quantity
    await db.execute(
        "UPDATE keryx_trades SET remaining_quantity = 4 WHERE id = $1",
        sample_trade,
    )
    return sample_trade


# =============================================================================
# Tests: create_partial_exit
# =============================================================================


class TestCreatePartialExit:
    """Test creating partial exit records."""

    @pytest.mark.asyncio
    async def test_create_first_partial_exit(self, trade_repo, sample_trade):
        """First partial exit gets sequence=1, populates all fields."""
        exit_data = PartialExitInput(
            trade_id=sample_trade,
            quantity=5,
            exit_price=6010.0,
            exit_reason="tp:remainder",
            pnl_points=10.0,
            closed_at=datetime.now(pytz.UTC),
        )

        result = await trade_repo.create_partial_exit(exit_data)

        assert result["trade_id"] == sample_trade
        assert result["exit_sequence"] == 1
        assert result["quantity"] == 5
        assert result["exit_reason"] == "tp:remainder"
        assert float(result["pnl_points"]) == 10.0

    @pytest.mark.asyncio
    async def test_level_tvid_stored_on_partial_exit(self, trade_repo, sample_trade, db):
        """level_tvid persists to DB when provided."""
        exit_data = PartialExitInput(
            trade_id=sample_trade,
            quantity=3,
            exit_price=6020.0,
            exit_reason="tp:fvg_demand_top",
            pnl_points=20.0,
            closed_at=datetime.now(pytz.UTC),
            level_tvid="532550",
        )

        result = await trade_repo.create_partial_exit(exit_data)
        assert result["level_tvid"] == "532550"

        row = await db.fetchrow(
            "SELECT level_tvid FROM trade_exits WHERE trade_id = $1 AND exit_sequence = 1",
            sample_trade,
        )
        assert row["level_tvid"] == "532550"

    @pytest.mark.asyncio
    async def test_level_tvid_null_when_not_provided(self, trade_repo, sample_trade, db):
        """level_tvid is NULL when caller doesn't supply one."""
        exit_data = PartialExitInput(
            trade_id=sample_trade,
            quantity=3,
            exit_price=6020.0,
            exit_reason="tp:remainder",
            pnl_points=20.0,
            closed_at=datetime.now(pytz.UTC),
        )

        result = await trade_repo.create_partial_exit(exit_data)
        assert result.get("level_tvid") is None

        row = await db.fetchrow(
            "SELECT level_tvid FROM trade_exits WHERE trade_id = $1 AND exit_sequence = 1",
            sample_trade,
        )
        assert row["level_tvid"] is None

    @pytest.mark.asyncio
    async def test_sequential_partial_exits_increment_sequence(self, trade_repo, sample_trade):
        """Two sequential inserts on the same trade get sequences 1 then 2."""
        exit1 = PartialExitInput(
            trade_id=sample_trade,
            quantity=3,
            exit_price=6010.0,
            exit_reason="tp:remainder",
            pnl_points=10.0,
            closed_at=datetime.now(pytz.UTC),
        )
        exit2 = PartialExitInput(
            trade_id=sample_trade,
            quantity=3,
            exit_price=6020.0,
            exit_reason="tp:remainder",
            pnl_points=20.0,
            closed_at=datetime.now(pytz.UTC),
        )

        result1 = await trade_repo.create_partial_exit(exit1)
        result2 = await trade_repo.create_partial_exit(exit2)

        assert result1["exit_sequence"] == 1
        assert result2["exit_sequence"] == 2

    @pytest.mark.asyncio
    async def test_sequence_unaffected_by_other_trades(self, trade_repo, db):
        """exit_sequence is per-trade — inserts on trade B don't shift trade A."""
        from uuid import uuid4

        trade_a = uuid4()
        trade_b = uuid4()
        for tid in (trade_a, trade_b):
            await db.execute(
                """
                INSERT INTO keryx_trades (
                    id, ticker, direction, entry_price, trading_account, status,
                    initial_quantity, remaining_quantity,
                    tighter_stop_triggered, manual, opened_at
                ) VALUES ($1, 'MES', 'long', 6000, 'Paper', 'open', 5, 5, FALSE, TRUE, NOW())
                """,
                tid,
            )

        for tid in (trade_b, trade_b, trade_a, trade_b):
            await trade_repo.create_partial_exit(
                PartialExitInput(
                    trade_id=tid,
                    quantity=1,
                    exit_price=6010.0,
                    exit_reason="tp:remainder",
                    pnl_points=10.0,
                    closed_at=datetime.now(pytz.UTC),
                )
            )

        a_seqs = [
            r["exit_sequence"]
            for r in await db.fetch(
                "SELECT exit_sequence FROM trade_exits WHERE trade_id = $1 ORDER BY exit_sequence",
                trade_a,
            )
        ]
        b_seqs = [
            r["exit_sequence"]
            for r in await db.fetch(
                "SELECT exit_sequence FROM trade_exits WHERE trade_id = $1 ORDER BY exit_sequence",
                trade_b,
            )
        ]
        assert a_seqs == [1], f"trade_a should have one exit at seq=1, got {a_seqs}"
        assert b_seqs == [1, 2, 3], f"trade_b should be 1..3, got {b_seqs}"


# =============================================================================
# Tests: decrement_remaining_quantity (atomic)
# =============================================================================


class TestDecrementRemainingQuantity:
    """Test atomic remaining_quantity decrement.

    These tests cover serial (single-call) semantics; concurrency is
    covered separately under TestPartialExitConcurrency below.
    """

    @pytest.mark.asyncio
    async def test_decrement_returns_new_remaining(self, trade_repo, sample_trade, db):
        """Decrement returns the post-decrement value and updates the row."""
        # sample_trade has remaining_quantity=10
        new_qty = await trade_repo.decrement_remaining_quantity(sample_trade, 3)

        assert new_qty == 7
        row = await db.fetchrow(
            "SELECT remaining_quantity FROM keryx_trades WHERE id = $1", sample_trade
        )
        assert row["remaining_quantity"] == 7

    @pytest.mark.asyncio
    async def test_decrement_to_zero(self, trade_repo, sample_trade, db):
        """Decrementing the full remaining quantity returns 0."""
        new_qty = await trade_repo.decrement_remaining_quantity(sample_trade, 10)

        assert new_qty == 0
        row = await db.fetchrow(
            "SELECT remaining_quantity FROM keryx_trades WHERE id = $1", sample_trade
        )
        assert row["remaining_quantity"] == 0

    @pytest.mark.asyncio
    async def test_decrement_returns_none_when_insufficient(self, trade_repo, sample_trade, db):
        """Insufficient remaining returns None and leaves the row unchanged."""
        new_qty = await trade_repo.decrement_remaining_quantity(sample_trade, 11)

        assert new_qty is None
        row = await db.fetchrow(
            "SELECT remaining_quantity FROM keryx_trades WHERE id = $1", sample_trade
        )
        assert row["remaining_quantity"] == 10, "atomic guard must not partially write"

    @pytest.mark.asyncio
    async def test_decrement_returns_none_when_closed(self, trade_repo, sample_trade, db):
        """Closed trades cannot be decremented (status guard)."""
        await db.execute("UPDATE keryx_trades SET status = 'closed' WHERE id = $1", sample_trade)

        new_qty = await trade_repo.decrement_remaining_quantity(sample_trade, 1)

        assert new_qty is None
        row = await db.fetchrow(
            "SELECT remaining_quantity FROM keryx_trades WHERE id = $1", sample_trade
        )
        assert row["remaining_quantity"] == 10

    @pytest.mark.asyncio
    async def test_decrement_returns_none_for_unknown_trade(self, trade_repo):
        """Unknown trade_id returns None instead of raising."""
        new_qty = await trade_repo.decrement_remaining_quantity(uuid4(), 1)
        assert new_qty is None

    @pytest.mark.asyncio
    async def test_decrement_zero_or_negative_raises(self, trade_repo, sample_trade):
        """slice_qty must be positive — guards against accidental no-ops."""
        with pytest.raises(ValueError, match="slice_qty must be positive"):
            await trade_repo.decrement_remaining_quantity(sample_trade, 0)
        with pytest.raises(ValueError, match="slice_qty must be positive"):
            await trade_repo.decrement_remaining_quantity(sample_trade, -1)


# =============================================================================
# Tests: unique constraint enforcement
# =============================================================================


class TestExitSequenceUniqueConstraint:
    """The (trade_id, exit_sequence) UNIQUE constraint added in migration 144
    is what gives create_partial_exit's retry loop its escape valve. Verify
    the constraint actually rejects duplicates so future regressions
    (e.g. constraint accidentally dropped) fail loudly here.
    """

    @pytest.mark.asyncio
    async def test_unique_constraint_blocks_duplicate(self, db, sample_trade):
        import asyncpg

        await db.execute(
            """
            INSERT INTO trade_exits (
                trade_id, exit_sequence, quantity, exit_price,
                exit_reason, pnl_points, closed_at
            ) VALUES ($1, 1, 1, 6010.0, 'tp:remainder', 10.0, NOW())
            """,
            sample_trade,
        )

        with pytest.raises(asyncpg.UniqueViolationError):
            await db.execute(
                """
                INSERT INTO trade_exits (
                    trade_id, exit_sequence, quantity, exit_price,
                    exit_reason, pnl_points, closed_at
                ) VALUES ($1, 1, 1, 6020.0, 'tp:remainder', 20.0, NOW())
                """,
                sample_trade,
            )


# =============================================================================
# Tests: sum_exit_quantities — defense-in-depth race-stuck recovery
# =============================================================================


class TestSumExitQuantities:
    """``sum_exit_quantities`` is read by the reconciler's race-stuck branch
    to decide whether Keryx-tracked partial exits already cover the full
    initial quantity.
    """

    @pytest.mark.asyncio
    async def test_no_exits_returns_zero(self, trade_repo, sample_trade):
        total = await trade_repo.sum_exit_quantities(sample_trade)
        assert total == 0

    @pytest.mark.asyncio
    async def test_sums_across_multiple_exits(self, trade_repo, sample_trade_with_partial_exits):
        """Two exit rows of qty=3 each → sum=6."""
        total = await trade_repo.sum_exit_quantities(sample_trade_with_partial_exits)
        assert total == 6

    @pytest.mark.asyncio
    async def test_isolated_per_trade(self, trade_repo, sample_trade, db):
        """Exits on a different trade don't leak into the sum."""
        from uuid import uuid4

        other_trade = uuid4()
        await db.execute(
            """
            INSERT INTO keryx_trades (
                    id, ticker, direction, entry_price, trading_account, status,
                    initial_quantity, remaining_quantity,
                    tighter_stop_triggered, manual, opened_at
                ) VALUES ($1, 'MES', 'long', 6000, 'Paper', 'open', 5, 5, FALSE, TRUE, NOW())
            """,
            other_trade,
        )
        await db.execute(
            """
            INSERT INTO trade_exits (
                trade_id, exit_sequence, quantity, exit_price,
                exit_reason, pnl_points, closed_at
            ) VALUES ($1, 1, 4, 6010.0, 'tp:remainder', 10.0, NOW())
            """,
            other_trade,
        )

        total = await trade_repo.sum_exit_quantities(sample_trade)
        assert total == 0, f"sample_trade has no exits; got {total}"


# =============================================================================
# Tests: activate_tighter_stop
# =============================================================================


class TestActivateTighterStop:
    """Test activating tighter stop."""

    @pytest.mark.asyncio
    async def test_activate_tighter_stop(self, trade_repo, sample_trade, db):
        """Should set tighter_stop_triggered to true and update stop_loss.price."""
        import json

        # Set up exit_settings with stop_loss
        await db.execute(
            "UPDATE keryx_trades SET exit_settings = $1::jsonb WHERE id = $2",
            json.dumps({"stop_loss": {"initial": 10.0}}),
            sample_trade,
        )

        await trade_repo.activate_tighter_stop(sample_trade, 5997.0)

        row = await db.fetchrow(
            "SELECT tighter_stop_triggered, exit_settings FROM keryx_trades WHERE id = $1",
            sample_trade,
        )
        assert row["tighter_stop_triggered"] is True
        exit_settings = (
            json.loads(row["exit_settings"])
            if isinstance(row["exit_settings"], str)
            else row["exit_settings"]
        )
        assert exit_settings["stop_loss"]["price"] == 5997.0

    @pytest.mark.asyncio
    async def test_activate_tighter_stop_idempotent(self, trade_repo, sample_trade, db):
        """Calling twice should not error."""
        import json

        await db.execute(
            "UPDATE keryx_trades SET exit_settings = $1::jsonb WHERE id = $2",
            json.dumps({"stop_loss": {"initial": 10.0}}),
            sample_trade,
        )

        await trade_repo.activate_tighter_stop(sample_trade, 5997.0)
        await trade_repo.activate_tighter_stop(sample_trade, 5997.0)

        row = await db.fetchrow(
            "SELECT tighter_stop_triggered FROM keryx_trades WHERE id = $1",
            sample_trade,
        )
        assert row["tighter_stop_triggered"] is True


# =============================================================================
# Tests: get_exits_for_trade
# =============================================================================


class TestGetExitsForTrade:
    """Test getting all exits for a trade."""

    @pytest.mark.asyncio
    async def test_no_exits_returns_empty(self, trade_repo, sample_trade):
        """Trade with no exits should return empty list."""
        exits = await trade_repo.get_exits_for_trade(sample_trade)
        assert exits == []

    @pytest.mark.asyncio
    async def test_returns_exits_in_order(self, trade_repo, sample_trade_with_partial_exits):
        """Should return exits ordered by sequence."""
        exits = await trade_repo.get_exits_for_trade(sample_trade_with_partial_exits)

        assert len(exits) == 2
        assert exits[0]["exit_sequence"] == 1
        assert exits[0]["exit_reason"] == "tp:remainder"
        assert exits[1]["exit_sequence"] == 2
        assert exits[1]["exit_reason"] == "tp:remainder"

    @pytest.mark.asyncio
    async def test_nonexistent_trade_returns_empty(self, trade_repo):
        """Nonexistent trade should return empty list."""
        exits = await trade_repo.get_exits_for_trade(uuid4())
        assert exits == []


# =============================================================================
# Tests: get_trades_with_remaining_quantity
# =============================================================================


class TestGetTradesWithRemainingQuantity:
    """Test getting trades with remaining quantity."""

    @pytest.mark.asyncio
    async def test_returns_open_trades_with_remaining(
        self, trade_repo, sample_trade_with_partial_exits
    ):
        """Should return open trades with remaining_quantity > 0."""
        trades = await trade_repo.get_trades_with_remaining_quantity("MES")

        assert len(trades) == 1
        assert trades[0]["remaining_quantity"] == 4

    @pytest.mark.asyncio
    async def test_excludes_zero_remaining(self, trade_repo, sample_trade, db):
        """Should exclude trades with remaining_quantity = 0."""
        await db.execute(
            "UPDATE keryx_trades SET remaining_quantity = 0 WHERE id = $1",
            sample_trade,
        )

        trades = await trade_repo.get_trades_with_remaining_quantity("MES")
        assert len(trades) == 0

    @pytest.mark.asyncio
    async def test_excludes_closed_trades(self, trade_repo, sample_trade, db):
        """Should exclude closed trades."""
        await db.execute(
            "UPDATE keryx_trades SET status = 'closed' WHERE id = $1",
            sample_trade,
        )

        trades = await trade_repo.get_trades_with_remaining_quantity("MES")
        assert len(trades) == 0

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, trade_repo, sample_trade):
        """Should filter by ticker."""
        # sample_trade is for MES
        trades = await trade_repo.get_trades_with_remaining_quantity("SPX")
        assert len(trades) == 0

    @pytest.mark.asyncio
    async def test_filters_by_account(self, trade_repo, sample_trade):
        """Should filter by account when specified."""
        trades = await trade_repo.get_trades_with_remaining_quantity("MES", account_name="Paper")
        assert len(trades) == 1

        trades = await trade_repo.get_trades_with_remaining_quantity("MES", account_name="Backtest")
        assert len(trades) == 0


# =============================================================================
# Concurrency tests — atomic decrement + atomic create_partial_exit
# =============================================================================
#
# These tests run on the unit_db_pool fixture (real pool, multiple connections)
# rather than the single-connection `db` fixture. asyncpg serializes ops at
# the connection level, so concurrent tests on a single connection collapse
# into sequential execution and won't exercise the race.

import asyncio

from tests.unit.conftest import concurrent_trade


class TestDecrementConcurrency:
    """Concurrent decrement_remaining_quantity has exact-once semantics."""

    @pytest.mark.asyncio
    async def test_two_concurrent_decrements_qty2_both_succeed(self, unit_db_pool):
        """qty=2, two concurrent decrement(1): returns are {0, 1}, final=0.

        Read-modify-write would return 1 from both callers and stick at 1.
        """
        repo = TradeRepository(unit_db_pool)
        async with concurrent_trade(unit_db_pool, quantity=2) as trade_id:
            results = await asyncio.gather(
                repo.decrement_remaining_quantity(trade_id, 1),
                repo.decrement_remaining_quantity(trade_id, 1),
            )

            assert all(r is not None for r in results), (
                f"both decrements must succeed on qty=2 trade; got {results}"
            )
            assert sorted(results) == [0, 1], (
                f"return values must cover {{0, 1}}; got {sorted(results)}"
            )

            async with unit_db_pool.acquire() as conn:
                final = await conn.fetchval(
                    "SELECT remaining_quantity FROM keryx_trades WHERE id = $1", trade_id
                )
            assert final == 0, f"final remaining must be 0; got {final}"

    @pytest.mark.asyncio
    async def test_oversell_qty1_one_loses_race(self, unit_db_pool):
        """qty=1, two concurrent decrement(1): one returns 0, the other None.

        The atomic guard is what keeps remaining_quantity from going negative.
        """
        repo = TradeRepository(unit_db_pool)
        async with concurrent_trade(unit_db_pool, quantity=1) as trade_id:
            results = await asyncio.gather(
                repo.decrement_remaining_quantity(trade_id, 1),
                repo.decrement_remaining_quantity(trade_id, 1),
            )

            successes = [r for r in results if r is not None]
            losses = [r for r in results if r is None]
            assert len(successes) == 1, f"exactly one decrement must succeed; got {results}"
            assert len(losses) == 1, f"exactly one decrement must lose race; got {results}"
            assert successes[0] == 0, f"winning decrement must return 0; got {successes[0]}"

            async with unit_db_pool.acquire() as conn:
                final = await conn.fetchval(
                    "SELECT remaining_quantity FROM keryx_trades WHERE id = $1", trade_id
                )
            assert final == 0, f"final remaining must be 0 (no negative drift); got {final}"

    @pytest.mark.asyncio
    async def test_high_concurrency_n10_returns_full_set(self, unit_db_pool):
        """qty=10, 10 concurrent decrement(1): returns are {0..9}, final=0."""
        repo = TradeRepository(unit_db_pool)
        async with concurrent_trade(unit_db_pool, quantity=10) as trade_id:
            results = await asyncio.gather(
                *[repo.decrement_remaining_quantity(trade_id, 1) for _ in range(10)]
            )

            assert all(r is not None for r in results), (
                f"all 10 decrements must succeed on qty=10 trade; got {results}"
            )
            assert sorted(results) == list(range(10)), (
                f"return values must cover full {{0..9}} set; got {sorted(results)}"
            )

            async with unit_db_pool.acquire() as conn:
                final = await conn.fetchval(
                    "SELECT remaining_quantity FROM keryx_trades WHERE id = $1", trade_id
                )
            assert final == 0, f"final remaining must be 0; got {final}"


class TestPartialExitConcurrency:
    """Concurrent create_partial_exit produces distinct exit_sequences.

    Backed by the ``trade_exits_trade_id_exit_sequence_key`` UNIQUE
    constraint plus ``create_partial_exit``'s retry-on-conflict loop.
    """

    @staticmethod
    def _make_input(trade_id, *, exit_price=6010.0, pnl_points=10.0, level_tvid=None):
        return PartialExitInput(
            trade_id=trade_id,
            quantity=1,
            exit_price=exit_price,
            exit_reason="tp:remainder",
            pnl_points=pnl_points,
            closed_at=datetime.now(pytz.UTC),
            level_tvid=level_tvid,
        )

    @pytest.mark.asyncio
    async def test_two_concurrent_inserts_get_distinct_sequences(self, unit_db_pool):
        """Two concurrent inserts succeed with sequences {1, 2}.

        Without the retry loop, one would propagate UniqueViolationError.
        """
        repo = TradeRepository(unit_db_pool)
        async with concurrent_trade(unit_db_pool, quantity=10) as trade_id:
            results = await asyncio.gather(
                repo.create_partial_exit(self._make_input(trade_id, pnl_points=10.0)),
                repo.create_partial_exit(self._make_input(trade_id, pnl_points=20.0)),
            )

            sequences = sorted(r["exit_sequence"] for r in results)
            assert sequences == [1, 2], f"sequences must be {{1, 2}}; got {sequences}"

            async with unit_db_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT exit_sequence FROM trade_exits "
                    "WHERE trade_id = $1 ORDER BY exit_sequence",
                    trade_id,
                )
            assert [r["exit_sequence"] for r in rows] == [1, 2], (
                f"DB rows must be sequences {{1, 2}}; got {[r['exit_sequence'] for r in rows]}"
            )

    @pytest.mark.asyncio
    async def test_high_concurrency_n10_no_duplicates(self, unit_db_pool):
        """10 concurrent inserts produce 10 distinct sequences {1..10}.

        Stresses the retry budget: each loser re-races against the next
        MAX, so the worst-case retry count for the last writer scales
        with N. The 20-attempt budget in ``create_partial_exit`` covers
        this test with headroom.
        """
        repo = TradeRepository(unit_db_pool)
        async with concurrent_trade(unit_db_pool, quantity=20) as trade_id:
            results = await asyncio.gather(
                *[
                    repo.create_partial_exit(self._make_input(trade_id, pnl_points=float(i)))
                    for i in range(10)
                ]
            )

            sequences = sorted(r["exit_sequence"] for r in results)
            assert sequences == list(range(1, 11)), (
                f"sequences must cover {{1..10}}; got {sequences}"
            )

            async with unit_db_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT exit_sequence FROM trade_exits WHERE trade_id = $1",
                    trade_id,
                )
            db_sequences = sorted(r["exit_sequence"] for r in rows)
            assert db_sequences == list(range(1, 11)), f"DB must hold {{1..10}}; got {db_sequences}"
            assert len(set(db_sequences)) == 10, (
                f"all 10 sequences must be distinct; got {db_sequences}"
            )

    @pytest.mark.asyncio
    async def test_concurrent_inserts_across_two_trades_dont_interfere(self, unit_db_pool):
        """Concurrent inserts on different trades each get their own sequence space."""
        repo = TradeRepository(unit_db_pool)
        async with concurrent_trade(unit_db_pool, quantity=10) as trade_a:
            async with concurrent_trade(unit_db_pool, quantity=10) as trade_b:
                await asyncio.gather(
                    repo.create_partial_exit(self._make_input(trade_a, pnl_points=1.0)),
                    repo.create_partial_exit(self._make_input(trade_b, pnl_points=2.0)),
                    repo.create_partial_exit(self._make_input(trade_a, pnl_points=3.0)),
                    repo.create_partial_exit(self._make_input(trade_b, pnl_points=4.0)),
                    repo.create_partial_exit(self._make_input(trade_a, pnl_points=5.0)),
                )

                async with unit_db_pool.acquire() as conn:
                    a_rows = await conn.fetch(
                        "SELECT exit_sequence FROM trade_exits "
                        "WHERE trade_id = $1 ORDER BY exit_sequence",
                        trade_a,
                    )
                    b_rows = await conn.fetch(
                        "SELECT exit_sequence FROM trade_exits "
                        "WHERE trade_id = $1 ORDER BY exit_sequence",
                        trade_b,
                    )
                assert [r["exit_sequence"] for r in a_rows] == [1, 2, 3], (
                    f"trade A must have {{1, 2, 3}}; got {[r['exit_sequence'] for r in a_rows]}"
                )
                assert [r["exit_sequence"] for r in b_rows] == [1, 2], (
                    f"trade B must have {{1, 2}}; got {[r['exit_sequence'] for r in b_rows]}"
                )
