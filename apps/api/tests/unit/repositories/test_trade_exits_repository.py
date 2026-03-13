"""
Unit tests for trade_exits repository methods.

Uses testcontainers for real database testing:
- create_partial_exit
- get_next_exit_sequence
- update_remaining_quantity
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
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account, status,
            quantity, initial_quantity, remaining_quantity, tighter_stop_triggered,
            manual, tags, opened_at
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
        """,
        trade_id,
        "MES",
        "long",
        Decimal("6000.00"),
        "Paper",
        "open",
        10,  # quantity
        10,  # initial_quantity
        10,  # remaining_quantity
        False,  # tighter_stop_triggered
        True,  # manual
        "test",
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
        "UPDATE trades SET remaining_quantity = 4 WHERE id = $1",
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
        """Creating first partial exit should work."""
        exit_data = PartialExitInput(
            trade_id=sample_trade,
            exit_sequence=1,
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
        """level_tvid should be stored in DB when provided (live path)."""
        exit_data = PartialExitInput(
            trade_id=sample_trade,
            exit_sequence=1,
            quantity=3,
            exit_price=6020.0,
            exit_reason="tp:fvg_demand_top",
            pnl_points=20.0,
            closed_at=datetime.now(pytz.UTC),
            level_tvid="532550",
        )

        result = await trade_repo.create_partial_exit(exit_data)
        assert result["level_tvid"] == "532550"

        # Verify persisted in DB
        row = await db.fetchrow(
            "SELECT level_tvid FROM trade_exits WHERE trade_id = $1 AND exit_sequence = 1",
            sample_trade,
        )
        assert row["level_tvid"] == "532550"

    @pytest.mark.asyncio
    async def test_level_tvid_null_when_not_provided(self, trade_repo, sample_trade, db):
        """level_tvid defaults to NULL when not provided."""
        exit_data = PartialExitInput(
            trade_id=sample_trade,
            exit_sequence=1,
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
    async def test_create_multiple_partial_exits(self, trade_repo, sample_trade):
        """Creating multiple partial exits should work."""
        exit1 = PartialExitInput(
            trade_id=sample_trade,
            exit_sequence=1,
            quantity=3,
            exit_price=6010.0,
            exit_reason="tp:remainder",
            pnl_points=10.0,
            closed_at=datetime.now(pytz.UTC),
        )
        exit2 = PartialExitInput(
            trade_id=sample_trade,
            exit_sequence=2,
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


# =============================================================================
# Tests: get_next_exit_sequence
# =============================================================================


class TestGetNextExitSequence:
    """Test getting next exit sequence number."""

    @pytest.mark.asyncio
    async def test_first_exit_returns_1(self, trade_repo, sample_trade):
        """First exit should have sequence 1."""
        seq = await trade_repo.get_next_exit_sequence(sample_trade)
        assert seq == 1

    @pytest.mark.asyncio
    async def test_after_two_exits_returns_3(self, trade_repo, sample_trade_with_partial_exits):
        """After 2 exits, next sequence should be 3."""
        seq = await trade_repo.get_next_exit_sequence(sample_trade_with_partial_exits)
        assert seq == 3

    @pytest.mark.asyncio
    async def test_nonexistent_trade_returns_1(self, trade_repo):
        """Nonexistent trade should return 1."""
        seq = await trade_repo.get_next_exit_sequence(uuid4())
        assert seq == 1


# =============================================================================
# Tests: update_remaining_quantity
# =============================================================================


class TestUpdateRemainingQuantity:
    """Test updating remaining quantity."""

    @pytest.mark.asyncio
    async def test_update_remaining_quantity(self, trade_repo, sample_trade, db):
        """Should update remaining quantity on trade."""
        await trade_repo.update_remaining_quantity(sample_trade, 5)

        row = await db.fetchrow(
            "SELECT remaining_quantity FROM trades WHERE id = $1",
            sample_trade,
        )
        assert row["remaining_quantity"] == 5

    @pytest.mark.asyncio
    async def test_update_to_zero(self, trade_repo, sample_trade, db):
        """Should allow updating to zero."""
        await trade_repo.update_remaining_quantity(sample_trade, 0)

        row = await db.fetchrow(
            "SELECT remaining_quantity FROM trades WHERE id = $1",
            sample_trade,
        )
        assert row["remaining_quantity"] == 0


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
            "UPDATE trades SET exit_settings = $1::jsonb WHERE id = $2",
            json.dumps({"stop_loss": {"initial": 10.0}}),
            sample_trade,
        )

        await trade_repo.activate_tighter_stop(sample_trade, 5997.0)

        row = await db.fetchrow(
            "SELECT tighter_stop_triggered, exit_settings FROM trades WHERE id = $1",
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
            "UPDATE trades SET exit_settings = $1::jsonb WHERE id = $2",
            json.dumps({"stop_loss": {"initial": 10.0}}),
            sample_trade,
        )

        await trade_repo.activate_tighter_stop(sample_trade, 5997.0)
        await trade_repo.activate_tighter_stop(sample_trade, 5997.0)

        row = await db.fetchrow(
            "SELECT tighter_stop_triggered FROM trades WHERE id = $1",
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
            "UPDATE trades SET remaining_quantity = 0 WHERE id = $1",
            sample_trade,
        )

        trades = await trade_repo.get_trades_with_remaining_quantity("MES")
        assert len(trades) == 0

    @pytest.mark.asyncio
    async def test_excludes_closed_trades(self, trade_repo, sample_trade, db):
        """Should exclude closed trades."""
        await db.execute(
            "UPDATE trades SET status = 'closed' WHERE id = $1",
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
