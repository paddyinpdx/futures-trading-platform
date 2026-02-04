"""
API tests for scale-out trade functionality.

Tests that trade endpoints correctly return scale-out fields:
- /trades/open: initial_quantity, remaining_quantity, partial_exits, realized_pnl_dollars
- /trades/closed: initial_quantity, exits array
- /trades/pending: initial_quantity
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest


class TestOpenTradesScaleOut:
    """Tests for scale-out fields in /trades/open endpoint."""

    @pytest.mark.asyncio
    async def test_open_trade_includes_scale_out_fields(self, client, db_pool, test_data):
        """Open trade response includes initial_quantity and remaining_quantity."""
        # Create a trade with scale-out fields
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES1|bullish|Test Signal|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13, $14, $15, $16
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"static_price": 5990}, "take_profit": {"static_price": 6020}}',
            "open",
            10,  # quantity
            10,  # initial_quantity
            5,  # remaining_quantity (5 closed via partial exit)
            True,  # runner_breakeven_triggered
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            # Find our test trade
            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test trade {trade_id} not found in response"

            # Verify scale-out fields are present
            assert "initial_quantity" in test_trade, "Missing initial_quantity field"
            assert "remaining_quantity" in test_trade, "Missing remaining_quantity field"
            assert "runner_breakeven_triggered" in test_trade, (
                "Missing runner_breakeven_triggered field"
            )

            # Verify values
            assert test_trade["initial_quantity"] == 10
            assert test_trade["remaining_quantity"] == 5
            assert test_trade["runner_breakeven_triggered"] is True

        finally:
            # Cleanup
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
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
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES1|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        # Create trade with partial exit
        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13, $14, $15, $16
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"static_price": 5990}}',
            "open",
            10,
            10,  # initial
            5,  # remaining
            False,
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
        )

        # Create partial exit record
        exit_time = datetime.utcnow() - timedelta(minutes=5)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            exit_id,
            trade_id,
            1,  # exit_sequence
            5,  # quantity
            Decimal("6010.00"),  # exit_price
            "target_1",  # exit_reason
            Decimal("10.00"),  # pnl_points
            Decimal("250.00"),  # pnl_dollars (5 contracts * 5 multiplier * 10 points)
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
            assert exit["exit_reason"] == "target_1"
            assert exit["points"] == 10.00
            assert exit["pnl_dollars"] == 250.00
            assert "closed_at" in exit

            # Verify realized_pnl_dollars
            assert "realized_pnl_dollars" in test_trade, "Missing realized_pnl_dollars"
            assert test_trade["realized_pnl_dollars"] == 250.00

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE id = $1", exit_id)
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_open_trade_no_exits_has_empty_partial_exits(self, client, db_pool):
        """Open trade without partial exits has no partial_exits field or empty array."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES1|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13, $14, $15, $16
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"static_price": 5990}}',
            "open",
            1,
            1,  # initial = remaining = 1 (no partial exits)
            1,
            False,
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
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
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestClosedTradesScaleOut:
    """Tests for scale-out fields in /trades/closed endpoint."""

    @pytest.mark.asyncio
    async def test_closed_trade_with_exits_includes_exits_array(self, client, db_pool):
        """Closed scale-out trade shows exits array with all partial exits."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()
        exit1_id = uuid4()
        exit2_id = uuid4()

        # Create alert and qualification
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES1|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        # Create closed trade (use "now" to avoid timezone edge cases)
        close_time = datetime.now(timezone.utc)
        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                pnl_dollars, pnl_pct,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source,
                closed_at, exit_reason
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10,
                $11, $12, $13,
                $14, $15,
                $16, $17, $18, $19,
                $20, $21
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "long",
            Decimal("6000.00"),
            Decimal("6020.00"),  # final exit price
            '{"stop_loss": {"static_price": 5990}}',
            "closed",
            10,
            10,  # initial
            0,  # remaining (fully closed)
            True,  # runner_be triggered during trade
            Decimal("750.00"),  # total pnl_dollars
            Decimal("0.25"),  # pnl_pct
            Decimal("0.30"),
            Decimal("0.05"),
            True,
            "test",
            close_time,
            "scale_out",  # indicates scale-out exit
        )

        # Create two partial exit records (relative to close_time)
        exit1_time = close_time - timedelta(minutes=30)
        exit2_time = close_time

        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            exit1_id,
            trade_id,
            1,
            5,
            Decimal("6010.00"),
            "target_1",
            Decimal("10.00"),
            Decimal("250.00"),
            exit1_time,
        )

        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            exit2_id,
            trade_id,
            2,
            5,
            Decimal("6020.00"),
            "target_2",
            Decimal("20.00"),
            Decimal("500.00"),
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

            # Verify scale-out fields
            assert test_trade["initial_quantity"] == 10, "initial_quantity should be 10"

            # Verify exits array
            assert "exits" in test_trade, "Missing exits array for scale-out trade"
            exits = test_trade["exits"]
            assert len(exits) == 2, f"Expected 2 exits, got {len(exits)}"

            # Verify exit order and content
            assert exits[0]["sequence"] == 1
            assert exits[0]["quantity"] == 5
            assert exits[0]["exit_price"] == 6010.00
            assert exits[0]["exit_reason"] == "target_1"
            assert exits[0]["points"] == 10.00
            assert exits[0]["pnl_dollars"] == 250.00

            assert exits[1]["sequence"] == 2
            assert exits[1]["quantity"] == 5
            assert exits[1]["exit_price"] == 6020.00
            assert exits[1]["exit_reason"] == "target_2"
            assert exits[1]["points"] == 20.00
            assert exits[1]["pnl_dollars"] == 500.00

        finally:
            await db_pool.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_closed_trade_single_exit_no_exits_array(self, client, db_pool):
        """Closed trade with single exit (non-scale-out) has no exits array."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES1|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        # Use "now" to avoid timezone edge cases when querying closed trades
        close_time = datetime.now(timezone.utc)
        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                pnl_dollars, pnl_pct,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source,
                closed_at, exit_reason
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10,
                $11, $12, $13,
                $14, $15,
                $16, $17, $18, $19,
                $20, $21
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "long",
            Decimal("6000.00"),
            Decimal("6015.00"),
            '{"stop_loss": {"static_price": 5990}}',
            "closed",
            1,
            1,  # initial = 1 (single contract)
            0,
            False,
            Decimal("75.00"),
            Decimal("0.25"),
            Decimal("0.30"),
            Decimal("0.05"),
            False,
            "test",
            close_time,
            "target_hit",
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
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestPendingTradesScaleOut:
    """Tests for scale-out fields in /trades/pending endpoint."""

    @pytest.mark.asyncio
    async def test_pending_trade_includes_initial_quantity(self, client, db_pool):
        """Pending trade includes initial_quantity field."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES1|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        # Create pending trade with scale-out quantity
        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, limit_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10,
                $11, $12, $13,
                $14, $15, $16, $17
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "long",
            Decimal("6000.00"),
            Decimal("5995.00"),  # limit price below current
            '{"stop_loss": {"static_price": 5980}, "take_profit": {"static_price": 6020}}',
            "pending",
            10,
            10,  # initial_quantity
            10,  # remaining = initial for pending
            False,
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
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
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestScaleOutDataTypes:
    """Tests for correct data type serialization in scale-out fields."""

    @pytest.mark.asyncio
    async def test_partial_exit_fields_are_numeric(self, client, db_pool):
        """Partial exit fields should be numeric (float), not strings."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()
        exit_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bullish",
            Decimal("6000.00"),
            "TEST|MES1|bullish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13, $14, $15, $16
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "long",
            Decimal("6000.00"),
            '{"stop_loss": {"static_price": 5990}}',
            "open",
            10,
            10,
            5,
            False,
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            exit_id,
            trade_id,
            1,
            5,
            Decimal("6010.50"),  # Use decimal to ensure proper conversion
            "target_1",
            Decimal("10.50"),
            Decimal("262.50"),
            datetime.utcnow(),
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
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


class TestShortPositionScaleOut:
    """
    Tests for scale-out fields with SHORT positions.

    Ensures that scale-out functionality works correctly for bearish trades,
    not just bullish/long trades. P&L calculations differ for shorts:
    - Short P&L = (entry_price - exit_price) * multiplier * quantity
    """

    @pytest.mark.asyncio
    async def test_short_open_trade_includes_scale_out_fields(self, client, db_pool):
        """Short open trade response includes initial_quantity and remaining_quantity."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES1|bearish|Test Signal|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13, $14, $15, $16
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "short",  # SHORT position
            Decimal("6000.00"),
            '{"stop_loss": {"static_price": 6010}, "take_profit": {"static_price": 5980}}',
            "open",
            10,
            10,  # initial_quantity
            5,  # remaining_quantity (5 closed via partial exit)
            True,
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
        )

        try:
            response = await client.get("trades/open")
            assert response.status_code == 200

            data = response.json()
            trades = data.get("trades", [])

            test_trade = next((t for t in trades if t["id"] == str(trade_id)), None)
            assert test_trade is not None, f"Test short trade {trade_id} not found"

            # Verify scale-out fields
            assert test_trade["direction"] == "short", "Direction should be short"
            assert test_trade["initial_quantity"] == 10
            assert test_trade["remaining_quantity"] == 5
            assert test_trade["runner_breakeven_triggered"] is True

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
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
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES1|bearish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13, $14, $15, $16
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "short",  # SHORT position
            Decimal("6000.00"),
            '{"stop_loss": {"static_price": 6010}}',
            "open",
            10,
            10,
            5,
            False,
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
        )

        # Create partial exit - for short, exit below entry is profit
        exit_time = datetime.utcnow() - timedelta(minutes=5)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            exit_id,
            trade_id,
            1,
            5,
            Decimal("5990.00"),  # Exit BELOW entry = profit for short
            "target_1",
            Decimal("10.00"),  # +10 points profit
            Decimal("250.00"),  # 5 contracts * $5/point * 10 points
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
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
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
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES1|bearish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        # Use "now" to avoid timezone edge cases when querying closed trades
        close_time = datetime.now(timezone.utc)
        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                pnl_dollars, pnl_pct,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source,
                closed_at, exit_reason
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10,
                $11, $12, $13,
                $14, $15,
                $16, $17, $18, $19,
                $20, $21
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "short",  # SHORT position
            Decimal("6000.00"),
            Decimal("5980.00"),  # Exit below entry = profit for short
            '{"stop_loss": {"static_price": 6010}}',
            "closed",
            10,
            10,
            0,
            True,
            Decimal("750.00"),  # Total profit
            Decimal("0.25"),
            Decimal("0.30"),
            Decimal("0.05"),
            True,
            "test",
            close_time,
            "scale_out",
        )

        exit1_time = close_time - timedelta(minutes=30)
        exit2_time = close_time

        # First exit: 5 contracts at 5990 (10 points profit)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            exit1_id,
            trade_id,
            1,
            5,
            Decimal("5990.00"),
            "target_1",
            Decimal("10.00"),
            Decimal("250.00"),
            exit1_time,
        )

        # Second exit: 5 contracts at 5980 (20 points profit)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            exit2_id,
            trade_id,
            2,
            5,
            Decimal("5980.00"),
            "target_2",
            Decimal("20.00"),
            Decimal("500.00"),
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
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)

    @pytest.mark.asyncio
    async def test_short_pending_trade_includes_initial_quantity(self, client, db_pool):
        """Short pending trade includes initial_quantity field."""
        trade_id = uuid4()
        alert_id = uuid4()
        confidence_id = uuid4()

        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES1|bearish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, limit_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10,
                $11, $12, $13,
                $14, $15, $16, $17
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "short",  # SHORT position
            Decimal("6000.00"),
            Decimal("6005.00"),  # Limit above current for short entry
            '{"stop_loss": {"static_price": 6020}, "take_profit": {"static_price": 5980}}',
            "pending",
            10,
            10,
            10,
            False,
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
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
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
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
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            alert_id,
            "MES1",
            "TEST",
            "bearish",
            Decimal("6000.00"),
            "TEST|MES1|bearish|Test|6000.00",
        )

        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            75,
            75,
            '{"tags": [], "action": "trade"}',
        )

        await db_pool.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, exit_settings, status, quantity,
                initial_quantity, remaining_quantity, runner_breakeven_triggered,
                peak_pnl_pct, max_drawdown_pct, breakeven_triggered, price_source
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9,
                $10, $11, $12,
                $13, $14, $15, $16
            )
            """,
            trade_id,
            confidence_id,
            "MES1",
            "Test",
            "short",
            Decimal("6000.00"),
            '{"stop_loss": {"static_price": 6020}}',
            "open",
            10,
            10,
            5,
            False,
            Decimal("0"),
            Decimal("0"),
            False,
            "test",
        )

        # Partial exit at a LOSS for short (exit above entry)
        exit_time = datetime.utcnow() - timedelta(minutes=5)
        await db_pool.execute(
            """
            INSERT INTO trade_exits (
                id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            exit_id,
            trade_id,
            1,
            5,
            Decimal("6010.00"),  # Exit ABOVE entry = LOSS for short
            "stop_loss",
            Decimal("-10.00"),  # -10 points loss
            Decimal("-250.00"),  # -$250 loss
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
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)
