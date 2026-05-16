"""
API tests for partial exit trade functionality.

Tests that trade endpoints correctly return partial exit fields:
- /trades/open: initial_quantity, remaining_quantity, partial_exits, realized_pnl_dollars
- /trades/closed: initial_quantity, exits array
- /trades/pending: initial_quantity
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from tests.conftest import in_session_now, in_session_open_close


class TestOpenTradesPartialExits:
    """Tests for partial exit fields in /trades/open endpoint."""

    @pytest.mark.asyncio
    async def test_open_trade_includes_partial_exit_fields(self, client, db_pool, test_data):
        """Open trade response includes initial_quantity and remaining_quantity."""
        # Create a trade with partial exit fields
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES|bullish|Test Signal|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                peak_pnl_pts, max_drawdown_pts
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                $9, $10, $11,
                $12, $13
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 10.0}, "take_profit": {"remainder": {"enabled": true, "points": 20.0}}}',
            "open",
            10,  # initial_quantity
            5,  # remaining_quantity (5 closed via partial exit)
            True,  # tighter_stop_triggered
            Decimal("0"),
            Decimal("0"),
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            # Find our test trade
            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test trade {trade_id} not found in response"

            # Verify partial exit fields are present
            assert "initial_quantity" in test_trade, "Missing initial_quantity field"
            assert "remaining_quantity" in test_trade, "Missing remaining_quantity field"
            assert "tighter_stop_triggered" in test_trade, "Missing tighter_stop_triggered field"

            # Verify values
            assert test_trade["initial_quantity"] == 10
            assert test_trade["remaining_quantity"] == 5
            assert test_trade["tighter_stop_triggered"] is True

        finally:
            # Cleanup
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_open_trade_with_partial_exits(self, client, db_pool):
        """Open trade with partial exits shows partial_exits array and realized_pnl."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()
        exit_id = uuid4()

        # Create alert and qualification
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        # Create trade with partial exit
        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                peak_pnl_pts, max_drawdown_pts
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                $9, $10, $11,
                $12, $13
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 10.0}}',
            "open",
            10,  # initial
            5,  # remaining
            False,
            Decimal("0"),
            Decimal("0"),
        )

        # Create partial exit record
        exit_time = datetime.now(timezone.utc) - timedelta(minutes=5)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit_id,
            trade_id,
            1,  # exit_sequence
            5,  # quantity
            Decimal("6010.00"),  # exit_price
            "tp:remainder",  # exit_reason
            Decimal("10.00"),  # pnl_points
            exit_time,
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test trade {trade_id} not found"

            # Verify partial_exits array is present and populated
            assert "partial_exits" in test_trade, "Missing partial_exits field"
            partial_exits = test_trade["partial_exits"]
            assert len(partial_exits) == 1, f"Expected 1 partial exit, got {len(partial_exits)}"

            # Verify partial exit structure
            exit = partial_exits[0]
            assert exit["sequence"] == 1
            assert exit["quantity"] == 5
            assert exit["exit_price"] == 6010.00
            assert exit["exit_reason"] == "tp:remainder"
            assert exit["points"] == 10.00
            assert exit["pnl_dollars"] == 250.00
            assert "closed_at" in exit

            # Verify realized_pnl_dollars
            assert "realized_pnl_dollars" in test_trade, "Missing realized_pnl_dollars"
            assert test_trade["realized_pnl_dollars"] == 250.00

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE id = $1", exit_id)
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_open_trade_no_exits_has_empty_partial_exits(self, client, db_pool):
        """Open trade without partial exits has no partial_exits field or empty array."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                peak_pnl_pts, max_drawdown_pts
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                $9, $10, $11,
                $12, $13
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 10.0}}',
            "open",
            1,  # initial_quantity
            1,  # remaining_quantity = initial (no partial exits)
            False,
            Decimal("0"),
            Decimal("0"),
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test trade {trade_id} not found"

            # Scale-out fields should still be present
            assert test_trade["initial_quantity"] == 1
            assert test_trade["remaining_quantity"] == 1

            # partial_exits should be absent or empty
            partial_exits = test_trade.get("partial_exits")
            if partial_exits is not None:
                assert partial_exits == [], "partial_exits should be empty or absent"

        finally:
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestClosedTradesPartialExits:
    """Tests for partial exit fields in /trades/closed endpoint."""

    @pytest.mark.asyncio
    async def test_closed_trade_with_exits_includes_exits_array(self, client, db_pool):
        """Closed trade with partial exits shows exits array with all partial exits."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()
        exit1_id = uuid4()
        exit2_id = uuid4()

        # Create alert and qualification
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        opened_at, close_time = in_session_open_close(duration_minutes=45)
        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                pnl_points,
                peak_pnl_pts, max_drawdown_pts,
                opened_at, closed_at
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13,
                $14, $15,
                $16, $17
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "long",
            Decimal("6000.00"),
            Decimal("6020.00"),  # final exit price
            '{"stop_loss": {"initial": 10.0}}',
            "closed",
            10,  # initial_quantity
            0,  # remaining_quantity (fully closed)
            True,  # tighter_stop triggered during trade
            Decimal("15.00"),  # pnl_points (750 / (5 * 10))
            Decimal("0.30"),
            Decimal("0.05"),
            opened_at,
            close_time,
        )

        # Create two partial exit records (relative to close_time)
        exit1_time = close_time - timedelta(minutes=30)
        exit2_time = close_time

        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit1_id,
            trade_id,
            1,
            5,
            Decimal("6010.00"),
            "tp:remainder",
            Decimal("10.00"),
            exit1_time,
        )

        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit2_id,
            trade_id,
            2,
            5,
            Decimal("6020.00"),
            "tp:remainder",
            Decimal("20.00"),
            exit2_time,
        )

        try:
            # Query without date param to use endpoint's default (today in engine timezone)
            response = await client.get("trades/closed")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test trade {trade_id} not found in closed trades"

            # Verify partial exit fields
            assert test_trade["initial_quantity"] == 10, "initial_quantity should be 10"

            # Verify exits array
            assert "exits" in test_trade, "Missing exits array for trade with partial exits"
            exits = test_trade["exits"]
            assert len(exits) == 2, f"Expected 2 exits, got {len(exits)}"

            # Verify exit order and content
            assert exits[0]["sequence"] == 1
            assert exits[0]["quantity"] == 5
            assert exits[0]["exit_price"] == 6010.00
            assert exits[0]["exit_reason"] == "tp:remainder"
            assert exits[0]["points"] == 10.00
            assert exits[0]["pnl_dollars"] == 250.00

            assert exits[1]["sequence"] == 2
            assert exits[1]["quantity"] == 5
            assert exits[1]["exit_price"] == 6020.00
            assert exits[1]["exit_reason"] == "tp:remainder"
            assert exits[1]["points"] == 20.00
            assert exits[1]["pnl_dollars"] == 500.00

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_closed_trade_single_exit_no_exits_array(self, client, db_pool):
        """Closed trade with single exit (no partial exits) has no exits array."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        opened_at, close_time = in_session_open_close(duration_minutes=15)
        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                pnl_points,
                peak_pnl_pts, max_drawdown_pts,
                opened_at, closed_at
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13,
                $14, $15,
                $16, $17
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "long",
            Decimal("6000.00"),
            Decimal("6015.00"),
            '{"stop_loss": {"initial": 10.0}}',
            "closed",
            1,  # initial_quantity (single contract)
            0,  # remaining_quantity (fully closed)
            False,
            Decimal("15.00"),  # pnl_points (75 / (5 * 1))
            Decimal("0.30"),
            Decimal("0.05"),
            opened_at,
            close_time,
        )

        try:
            # Query without date param to use endpoint's default (today in engine timezone)
            response = await client.get("trades/closed")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test trade {trade_id} not found"

            # For single-contract trades, exits should be absent or empty
            exits = test_trade.get("exits")
            if exits is not None:
                assert exits == [], "Single-contract trade should have no exits array"

            # initial_quantity should still be present
            assert test_trade.get("initial_quantity") == 1

        finally:
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestPendingTradesPartialExits:
    """Tests for partial exit fields in /trades/pending endpoint."""

    @pytest.mark.asyncio
    async def test_pending_trade_includes_initial_quantity(self, client, db_pool):
        """Pending trade includes initial_quantity field."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        # Post-migration 145: trades.quantity / limit_price / price_source
        # were dropped. limit_price lives on keryx_orders.intended_price
        # for the entry leg; size is initial_quantity / remaining_quantity.
        await db_pool.execute(
            """
            WITH inserted AS (
                INSERT INTO keryx_trades (
                    id, trade_alert_qualification_id, ticker, trading_account, direction,
                    entry_price, exit_settings, status,
                    initial_quantity, remaining_quantity, tighter_stop_triggered,
                    peak_pnl_pts, max_drawdown_pts, opened_at
                ) VALUES (
                    $1, $2, $3, $4, $5,
                    $6, $7, $8,
                    $9, $9, $10,
                    $11, $12, $13
                )
                RETURNING id, initial_quantity
            ),
            brackets AS (
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                SELECT id, 1, initial_quantity FROM inserted
                RETURNING id, trade_id
            )
            INSERT INTO keryx_orders
              (trade_id, bracket_id, order_role, order_type, intended_price, intended_quantity)
            SELECT b.trade_id, b.id, 'entry', 'LMT', $14::numeric, i.initial_quantity
            FROM brackets b JOIN inserted i ON i.id = b.trade_id
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 20.0}, "take_profit": {"remainder": {"enabled": true, "points": 20.0}}}',
            "pending",
            10,
            False,
            Decimal("0"),
            Decimal("0"),
            in_session_now(),
            Decimal("5995.00"),
        )

        try:
            response = await client.get("trades/pending")
            assert response.status_code == 200

            data = response.json()
            pending_trades = data.get("pending_trades", [])

            test_trade = next((t for t in pending_trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test pending trade {trade_id} not found"

            # Verify initial_quantity is present
            assert "initial_quantity" in test_trade, "Missing initial_quantity field"
            assert test_trade["initial_quantity"] == 10

        finally:
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestPartialExitDataTypes:
    """Tests for correct data type serialization in partial exit fields."""

    @pytest.mark.asyncio
    async def test_partial_exit_fields_are_numeric(self, client, db_pool):
        """Partial exit fields should be numeric (float), not strings."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()
        exit_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                peak_pnl_pts, max_drawdown_pts
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                $9, $10, $11,
                $12, $13
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 10.0}}',
            "open",
            10,  # initial_quantity
            5,  # remaining_quantity (partial-filled scenario)
            False,
            Decimal("0"),
            Decimal("0"),
        )

        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit_id,
            trade_id,
            1,
            5,
            Decimal("6010.50"),  # Use decimal to ensure proper conversion
            "tp:remainder",
            Decimal("10.50"),
            datetime.now(timezone.utc),
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None

            partial_exits = test_trade.get("partial_exits", [])
            assert len(partial_exits) == 1

            exit = partial_exits[0]

            # Verify all numeric fields are actually numeric
            assert isinstance(exit["exit_price"], (int, float)), (
                f"exit_price should be numeric, got {type(exit['exit_price'])}"
            )
            assert isinstance(exit["points"], (int, float)), (
                f"points should be numeric, got {type(exit['points'])}"
            )
            assert isinstance(exit["pnl_dollars"], (int, float)), (
                f"pnl_dollars should be numeric, got {type(exit['pnl_dollars'])}"
            )
            assert isinstance(exit["quantity"], int), (
                f"quantity should be int, got {type(exit['quantity'])}"
            )
            assert isinstance(exit["sequence"], int), (
                f"sequence should be int, got {type(exit['sequence'])}"
            )

            # Verify realized_pnl_dollars is numeric
            realized = test_trade.get("realized_pnl_dollars")
            if realized is not None:
                assert isinstance(realized, (int, float)), (
                    f"realized_pnl_dollars should be numeric, got {type(realized)}"
                )

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE id = $1", exit_id)
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestShortPositionPartialExits:
    """
    Tests for partial exit fields with SHORT positions.

    Ensures that partial exit functionality works correctly for bearish trades,
    not just bullish/long trades. P&L calculations differ for shorts:
    - Short P&L = (entry_price - exit_price) * multiplier * quantity
    """

    @pytest.mark.asyncio
    async def test_short_open_trade_includes_partial_exit_fields(self, client, db_pool):
        """Short open trade response includes initial_quantity and remaining_quantity."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES|bearish|Test Signal|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                peak_pnl_pts, max_drawdown_pts
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                $9, $10, $11,
                $12, $13
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "short",  # SHORT position
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 10.0}, "take_profit": {"remainder": {"enabled": true, "points": 20.0}}}',
            "open",
            10,  # initial_quantity
            5,  # remaining_quantity (5 closed via partial exit)
            True,
            Decimal("0"),
            Decimal("0"),
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test short trade {trade_id} not found"

            # Verify partial exit fields
            assert test_trade["direction"] == "short", "Direction should be short"
            assert test_trade["initial_quantity"] == 10
            assert test_trade["remaining_quantity"] == 5
            assert test_trade["tighter_stop_triggered"] is True

        finally:
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_short_open_trade_with_partial_exits(self, client, db_pool):
        """Short open trade with partial exits shows correct P&L calculation.

        For shorts: P&L = (entry - exit) * multiplier * quantity
        Entry 6000, exit 5990 = +10 points profit per contract
        """
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()
        exit_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES|bearish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                peak_pnl_pts, max_drawdown_pts
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                $9, $10, $11,
                $12, $13
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "short",  # SHORT position
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 10.0}}',
            "open",
            10,  # initial_quantity
            5,  # remaining_quantity
            False,
            Decimal("0"),
            Decimal("0"),
        )

        # Create partial exit - for short, exit below entry is profit
        exit_time = datetime.now(timezone.utc) - timedelta(minutes=5)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit_id,
            trade_id,
            1,
            5,
            Decimal("5990.00"),  # Exit BELOW entry = profit for short
            "tp:remainder",
            Decimal("10.00"),  # +10 points profit
            exit_time,
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test short trade {trade_id} not found"

            # Verify direction
            assert test_trade["direction"] == "short"

            # Verify partial exits
            partial_exits = test_trade.get("partial_exits", [])
            assert len(partial_exits) == 1

            exit = partial_exits[0]
            assert exit["exit_price"] == 5990.00
            assert exit["points"] == 10.00  # Positive = profit for short
            assert exit["pnl_dollars"] == 250.00  # Positive = profit

            # Verify realized P&L
            assert test_trade["realized_pnl_dollars"] == 250.00

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE id = $1", exit_id)
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_short_closed_trade_with_exits(self, client, db_pool):
        """Short closed trade shows exits array with correct P&L."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()
        exit1_id = uuid4()
        exit2_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES|bearish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        opened_at, close_time = in_session_open_close(duration_minutes=45)
        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                pnl_points,
                peak_pnl_pts, max_drawdown_pts,
                opened_at, closed_at
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13,
                $14, $15,
                $16, $17
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "short",  # SHORT position
            Decimal("6000.00"),
            Decimal("5980.00"),  # Exit below entry = profit for short
            '{"stop_loss": {"initial": 10.0}}',
            "closed",
            10,  # initial_quantity
            0,  # remaining_quantity (all closed)
            True,
            Decimal("15.00"),  # pnl_points (750 / (5 * 10))
            Decimal("0.30"),
            Decimal("0.05"),
            opened_at,
            close_time,
        )

        exit1_time = close_time - timedelta(minutes=30)
        exit2_time = close_time

        # First exit: 5 contracts at 5990 (10 points profit)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit1_id,
            trade_id,
            1,
            5,
            Decimal("5990.00"),
            "tp:remainder",
            Decimal("10.00"),
            exit1_time,
        )

        # Second exit: 5 contracts at 5980 (20 points profit)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit2_id,
            trade_id,
            2,
            5,
            Decimal("5980.00"),
            "tp:remainder",
            Decimal("20.00"),
            exit2_time,
        )

        try:
            # Query without date param to use endpoint's default (today in engine timezone)
            response = await client.get("trades/closed")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test short trade {trade_id} not found"

            # Verify direction
            assert test_trade["direction"] == "short"
            assert test_trade["initial_quantity"] == 10

            # Verify exits array
            exits = test_trade.get("exits", [])
            assert len(exits) == 2

            # First exit
            assert exits[0]["exit_price"] == 5990.00
            assert exits[0]["points"] == 10.00
            assert exits[0]["pnl_dollars"] == 250.00

            # Second exit
            assert exits[1]["exit_price"] == 5980.00
            assert exits[1]["points"] == 20.00
            assert exits[1]["pnl_dollars"] == 500.00

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_short_pending_trade_includes_initial_quantity(self, client, db_pool):
        """Short pending trade includes initial_quantity field."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES|bearish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        # Post-migration 145: trades.quantity / limit_price / price_source
        # were dropped. limit_price lives on keryx_orders.intended_price.
        await db_pool.execute(
            """
            WITH inserted AS (
                INSERT INTO keryx_trades (
                    id, trade_alert_qualification_id, ticker, trading_account, direction,
                    entry_price, exit_settings, status,
                    initial_quantity, remaining_quantity, tighter_stop_triggered,
                    peak_pnl_pts, max_drawdown_pts, opened_at
                ) VALUES (
                    $1, $2, $3, $4, $5,
                    $6, $7, $8,
                    $9, $9, $10,
                    $11, $12, $13
                )
                RETURNING id, initial_quantity
            ),
            brackets AS (
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                SELECT id, 1, initial_quantity FROM inserted
                RETURNING id, trade_id
            )
            INSERT INTO keryx_orders
              (trade_id, bracket_id, order_role, order_type, intended_price, intended_quantity)
            SELECT b.trade_id, b.id, 'entry', 'LMT', $14::numeric, i.initial_quantity
            FROM brackets b JOIN inserted i ON i.id = b.trade_id
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "short",
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 20.0}, "take_profit": {"remainder": {"enabled": true, "points": 20.0}}}',
            "pending",
            10,
            False,
            Decimal("0"),
            Decimal("0"),
            in_session_now(),
            Decimal("6005.00"),
        )

        try:
            response = await client.get("trades/pending")
            assert response.status_code == 200

            data = response.json()
            pending_trades = data.get("pending_trades", [])

            test_trade = next((t for t in pending_trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test short pending trade {trade_id} not found"

            assert test_trade["direction"] == "short"
            assert test_trade["initial_quantity"] == 10

        finally:
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_short_partial_exit_losing_trade(self, client, db_pool):
        """Short trade with partial exit at a loss shows negative P&L.

        For shorts, exit ABOVE entry = loss.
        Entry 6000, exit 6010 = -10 points loss per contract.
        """
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()
        exit_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES|bearish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            confidence_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                peak_pnl_pts, max_drawdown_pts
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                $9, $10, $11,
                $12, $13
            )
            """,
            trade_id,
            confidence_id,
            "MES",
            "Test",
            "short",
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 20.0}}',
            "open",
            10,  # initial_quantity
            5,  # remaining_quantity
            False,
            Decimal("0"),
            Decimal("0"),
        )

        # Partial exit at a LOSS for short (exit above entry)
        exit_time = datetime.now(timezone.utc) - timedelta(minutes=5)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit_id,
            trade_id,
            1,
            5,
            Decimal("6010.00"),  # Exit ABOVE entry = LOSS for short
            "stop_loss",
            Decimal("-10.00"),  # -10 points loss
            exit_time,
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None

            partial_exits = test_trade.get("partial_exits", [])
            assert len(partial_exits) == 1

            exit = partial_exits[0]
            assert exit["exit_price"] == 6010.00
            assert exit["points"] == -10.00  # Negative = loss for short
            assert exit["pnl_dollars"] == -250.00  # Negative = loss

            # Realized P&L should be negative
            assert test_trade["realized_pnl_dollars"] == -250.00

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE id = $1", exit_id)
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestPnlDollarsInvariant:
    """pnl_dollars must equal realized + unrealized for open trades with partial exits."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("direction", "alert_direction", "exit_price", "current_price"),
        [
            ("short", "bearish", Decimal("5990.00"), Decimal("5985.00")),
            ("long", "bullish", Decimal("6010.00"), Decimal("6015.00")),
        ],
        ids=["short", "long"],
    )
    async def test_pnl_dollars_equals_realized_plus_unrealized(
        self, client, db_pool, direction, alert_direction, exit_price, current_price
    ):
        """Regression: pnl_dollars was previously set to unrealized only, causing
        the frontend's (pnl_dollars - realized_pnl_dollars) to go negative even when
        the remaining position was in profit.
        """
        trade_id = uuid4()
        alert_id = uuid4()
        qual_id = uuid4()
        exit_id = uuid4()
        price_id = None

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES",
            "TEST",
            alert_direction,
            Decimal("6000.00"),
            f"TEST|MES|{alert_direction}|Test|6000.00",
        )
        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, $3)
            """,
            qual_id,
            alert_id,
            '{"tags": [], "action": "trade"}',
        )
        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status,
                initial_quantity, remaining_quantity, tighter_stop_triggered,
                peak_pnl_pts, max_drawdown_pts
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                $9, $10, $11,
                $12, $13
            )
            """,
            trade_id,
            qual_id,
            "MES",
            "Test",
            direction,
            Decimal("6000.00"),
            '{"stop_loss": {"initial": 10.0}}',
            "open",
            10,  # initial_quantity
            5,  # remaining_quantity
            False,
            Decimal("0"),
            Decimal("0"),
        )
        exit_time = datetime.now(timezone.utc) - timedelta(minutes=5)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            exit_id,
            trade_id,
            1,
            5,
            exit_price,
            "tp:key_level",
            Decimal("10.00"),
            exit_time,
        )
        # Entry 6000, exit at ±10 pts, current at ±15 pts → 5 remaining at +15 pts each
        row = await db_pool.fetchrow(
            """
            INSERT INTO prices (ticker, price, source)
            VALUES ($1, $2, $3)
            RETURNING id
            """,
            "MES",
            current_price,
            "test",
        )
        price_id = row["id"]

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            trades = response.json().get("trades", [])
            trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert trade is not None, f"Trade {trade_id} not found in open trades"

            # MES multiplier = $5/pt
            # Realized: 5 contracts × 10 pts × $5 = $250
            # Unrealized: 5 contracts × 15 pts × $5 = $375
            # Total: $625
            realized = trade["realized_pnl_dollars"]
            pnl_total = trade["pnl_dollars"]
            unrealized = pnl_total - realized

            assert realized == 250.00, f"Expected realized $250, got ${realized}"
            assert unrealized == 375.00, f"Expected unrealized $375, got ${unrealized}"
            assert pnl_total == 625.00, f"Expected total $625, got ${pnl_total}"

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE id = $1", exit_id)
            await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)
            if price_id:
                await db_pool.execute("DELETE FROM prices WHERE id = $1", price_id)
