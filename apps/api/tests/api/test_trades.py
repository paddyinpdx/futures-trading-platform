"""
API tests for trades endpoints.

Tests the trading router which handles trade CRUD operations,
pending orders, and trade parameter updates.
"""

import json
from datetime import datetime, timezone
from uuid import uuid4

import pytz

import pytest

from tests.conftest import in_session_now


class TestTradesAPI:
    """Tests for trades endpoints."""

    @pytest.mark.asyncio
    async def test_get_pending_trades(self, client):
        """GET trades/pending - get pending limit orders"""
        response = await client.get("trades/pending")

        assert response.status_code == 200
        data = response.json()

        assert "pending_trades" in data
        assert "count" in data
        assert isinstance(data["pending_trades"], list)


class TestTradeOperationsAPI:
    """Tests for trade modification endpoints."""

    @pytest.mark.asyncio
    async def test_cancel_nonexistent_pending_trade(self, client):
        """POST trades/{id}/cancel - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.post(f"trades/{fake_id}/cancel")

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_cancel_invalid_uuid(self, client):
        """POST trades/{id}/cancel - invalid UUID format"""
        response = await client.post("trades/not-a-uuid/cancel")

        assert response.status_code in (400, 422)

    @pytest.mark.asyncio
    async def test_update_price_profit_target_nonexistent(self, client):
        """PATCH trades/{id}/price-profit-target - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/price-profit-target", json={"price_profit_target": 6050.00}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_price_stop_loss_nonexistent(self, client):
        """PATCH trades/{id}/price-stop-loss - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/price-stop-loss", json={"price_stop_loss": 5950.00}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_mode_nonexistent(self, client):
        """PATCH trades/{id}/mode - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(f"trades/{fake_id}/mode", json={"mode": "runner"})

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_close_trade_nonexistent(self, client):
        """POST trades/{id}/close - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.post(f"trades/{fake_id}/close")

        assert response.status_code == 404


class TestManualTradeAPI:
    """Tests for manual trade operations."""

    @pytest.mark.asyncio
    async def test_open_manual_trade_missing_direction(self, client):
        """POST trades/manual - missing required direction returns 422"""
        response = await client.post("trades/manual", json={"ticker": "SPX", "price": 6000})

        assert response.status_code == 422  # Pydantic validation error
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_open_manual_trade_invalid_direction(self, client):
        """POST trades/manual - invalid direction value returns 422"""
        response = await client.post(
            "trades/manual", json={"ticker": "SPX", "direction": "sideways", "price": 6000}
        )

        assert response.status_code == 422  # Pydantic validation error
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_open_manual_trade_missing_price(self, client):
        """POST trades/manual - missing required price returns 422"""
        response = await client.post("trades/manual", json={"ticker": "SPX", "direction": "long"})

        assert response.status_code == 422  # Pydantic validation error
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_close_all_trades(self, client):
        """POST trades/close-all - close all open trades"""
        response = await client.post("trades/close-all")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()
        # Either success or error in body
        assert "status" in data or "error" in data


class TestPendingTradesDataTypes:
    """Tests for pending trades data type serialization.

    Creates pending trades with opened_at=NOW() so they pass the endpoint's
    today-session filter.
    """

    PENDING_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
    CANCELLED_ID = "b2c3d4e5-f6a7-8901-bcde-f12345678901"

    # Post-migration 145: trades.quantity / limit_price / price_source dropped.
    # The pending entry's limit_price now lives on keryx_orders.intended_price
    # for the entry leg; the test inserts both rows so the /trades/pending
    # query returns the surface fields it expects.
    INSERT_PENDING = """
        WITH inserted AS (
          INSERT INTO keryx_trades (id, opened_at, ticker, direction, entry_price, status,
              trading_account, manual,
              initial_quantity, remaining_quantity, exit_settings)
          VALUES
              ($1, $3, 'MES', 'long', 6000.00, 'pending', 'TestAccount',
               FALSE, 2, 2,
               '{"stop_loss": {"price": 5990.00, "initial": 10.0}, "take_profit": {"remainder": {"enabled": true, "points": 20.0}}}'),
              ($2, $3, 'MES', 'short', 6050.00, 'cancelled', 'TestAccount',
               FALSE, 1, 1,
               '{"stop_loss": {"price": 6060.00, "initial": 10.0}, "take_profit": {"remainder": {"enabled": true, "points": 20.0}}}')
          RETURNING id, entry_price, initial_quantity
        ),
        brackets AS (
          INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
          SELECT id, 1, initial_quantity FROM inserted
          RETURNING id, trade_id
        )
        INSERT INTO keryx_orders
          (trade_id, bracket_id, order_role, order_type, intended_price, intended_quantity)
        SELECT b.trade_id, b.id, 'entry', 'LMT', i.entry_price, i.initial_quantity
        FROM brackets b JOIN inserted i ON i.id = b.trade_id
    """

    # FK from keryx_orders → keryx_brackets → trades cascades on delete,
    # so dropping the trades rows cleans everything up.
    CLEANUP = "DELETE FROM keryx_trades WHERE id IN ($1, $2)"

    @pytest.mark.asyncio
    async def test_get_pending_trades_returns_float_limit_price(self, client, db_pool):
        """GET trades/pending - limit_price should be float, not string."""
        await db_pool.execute(
            self.INSERT_PENDING, self.PENDING_ID, self.CANCELLED_ID, in_session_now()
        )
        try:
            response = await client.get("trades/pending")
            assert response.status_code == 200
            data = response.json()

            pending_trades = data.get("pending_trades", [])
            assert len(pending_trades) > 0, "Expected pending trades created by test fixture"
            for trade in pending_trades:
                if trade.get("limit_price") is not None:
                    assert isinstance(trade["limit_price"], (int, float)), (
                        f"limit_price should be numeric, got {type(trade['limit_price'])}"
                    )
                if trade.get("entry_price") is not None:
                    assert isinstance(trade["entry_price"], (int, float)), (
                        f"entry_price should be numeric, got {type(trade['entry_price'])}"
                    )
                if trade.get("price_profit_target") is not None:
                    assert isinstance(trade["price_profit_target"], (int, float)), (
                        f"price_profit_target should be numeric, got {type(trade['price_profit_target'])}"
                    )
                if trade.get("stop") is not None:
                    assert isinstance(trade["stop"]["price"], (int, float, type(None))), (
                        f"stop.price should be numeric or null, got {type(trade['stop']['price'])}"
                    )
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID, self.CANCELLED_ID)

    @pytest.mark.asyncio
    async def test_get_pending_trades_response_structure(self, client, db_pool):
        """GET trades/pending - verify response structure matches transformer output."""
        await db_pool.execute(
            self.INSERT_PENDING, self.PENDING_ID, self.CANCELLED_ID, in_session_now()
        )
        try:
            response = await client.get("trades/pending")
            assert response.status_code == 200
            data = response.json()

            expected_fields = [
                "id",
                "ticker",
                "direction",
                "status",
                # Post-migration 145: response surfaces initial_quantity (the
                # immutable original size) — `trades.quantity` was dropped.
                "initial_quantity",
                "limit_price",
                "price_profit_target",
                "stop",
                "opened_at",
                "exit_reason",
            ]

            pending_trades = data.get("pending_trades", [])
            assert len(pending_trades) > 0, "Expected pending trades created by test fixture"
            for trade in pending_trades:
                for field in expected_fields:
                    assert field in trade, f"Missing field '{field}' in pending trade response"
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID, self.CANCELLED_ID)

    @pytest.mark.asyncio
    async def test_get_pending_trades_exit_reason_for_cancelled(self, client, db_pool):
        """GET trades/pending - cancelled pending orders should have exit_reason derived from status."""
        await db_pool.execute(
            self.INSERT_PENDING, self.PENDING_ID, self.CANCELLED_ID, in_session_now()
        )
        try:
            response = await client.get("trades/pending")
            assert response.status_code == 200
            data = response.json()

            cancellation_statuses = {"cancelled", "expired", "invalidated"}

            pending_trades = data.get("pending_trades", [])
            assert len(pending_trades) > 0, "Expected pending trades created by test fixture"
            for trade in pending_trades:
                exit_reason = trade.get("exit_reason")
                status = trade.get("status")

                if status == "pending":
                    assert exit_reason is None, "Active pending order should have exit_reason=null"

                if status in cancellation_statuses:
                    assert exit_reason == status, (
                        f"exit_reason should match status '{status}', got '{exit_reason}'"
                    )
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID, self.CANCELLED_ID)


class TestManualTradeLimitOrders:
    """Tests for manual trade limit order behavior."""

    @pytest.mark.asyncio
    async def test_manual_trade_with_targets_validation(self, client):
        """POST trades/manual - targets with valid params is accepted.

        This test verifies that valid targets pass validation.
        The actual trade creation may fail due to missing dependencies (broker,
        trading engine, etc.) in test environment - that's expected.
        """
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "short",
                "price": 6950.0,
                "targets": [{"points": 30.0, "quantity": 1}],
                "price_stop_loss": 6970.0,
            },
        )

        # 200 = success, 400 = market closed, 503 = service unavailable (no price data)
        # The key is it doesn't return 422 (validation error) for valid params
        assert response.status_code != 422, "Valid params should not fail validation"

    @pytest.mark.asyncio
    async def test_manual_trade_invalid_ticker_rejected(self, client):
        """POST trades/manual - invalid ticker returns validation error."""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "INVALID",
                "direction": "bullish",
                "price": 100.0,
            },
        )

        assert response.status_code == 422  # Validation error


class TestBacktestOpenPositions:
    """Tests for backtest open trades visibility on Dashboard.

    Regression test: when viewing today with the backtest toggle on,
    open trades from the backtest run must appear. The /trades/closed
    endpoint returns them in open_positions, but /trades/open only
    returns non-backtest trades — so the Dashboard (which uses /trades/open
    for today) silently drops them.
    """

    @pytest.mark.asyncio
    async def test_backtest_open_trade_visible_in_closed_endpoint(self, client, test_data):
        """GET /trades/closed with backtest toggle returns open backtest trades in open_positions."""
        import pytz

        # Use a fixed date with time well within the session (10 AM PT)
        # to avoid session boundary issues when test runs after 3 PM PT
        pt = pytz.timezone("America/Los_Angeles")
        target_date = "2026-03-20"
        opened_at = pt.localize(datetime(2026, 3, 20, 10, 0))
        run_id = await test_data.insert_backtest_run(date_start=target_date)

        await test_data.create_trade(
            direction="short",
            status="open",
            entry_price=24500.0,
            backtest_run_id=run_id,
            opened_at=opened_at,
        )

        response = await client.get(
            "trades/closed",
            params={"date": target_date, "exclude_backtest": False, "backtest_run_id": run_id},
        )
        assert response.status_code == 200
        data = response.json()

        open_positions = data.get("open_positions", [])
        assert len(open_positions) >= 1, (
            "Backtest open trade should appear in /trades/closed open_positions"
        )

    @pytest.mark.asyncio
    async def test_open_endpoint_includes_backtest_trades_when_toggled(self, client, test_data):
        """GET /trades/open?exclude_backtest=false returns backtest open trades.

        Regression: commit d96ed594 unified the Dashboard's today path to always
        use /trades/open via fetchAll(), but this endpoint was hardcoded to
        non-backtest trades only. Backtest open trades became invisible in the
        Open Positions section even though stats correctly counted them.
        """
        # Use PT date to match the endpoint's timezone (America/Los_Angeles)
        today = datetime.now(pytz.timezone("America/Los_Angeles")).strftime("%Y-%m-%d")
        run_id = await test_data.insert_backtest_run(date_start=today)

        trade_id = await test_data.create_trade(
            direction="short",
            status="open",
            entry_price=24500.0,
            backtest_run_id=run_id,
            opened_at=datetime.now(timezone.utc),
        )

        response = await client.get("trades/open", params={"exclude_backtest": False})
        assert response.status_code == 200
        data = response.json()

        open_trade_ids = [t["id"] for t in data.get("trades", [])]
        assert trade_id in open_trade_ids, (
            "Backtest open trade must be returned by /trades/open?exclude_backtest=false"
        )


class TestCloseAllBacktestTrades:
    """Tests for close-all respecting backtest scoping.

    Regression: close-all hardcoded backtest_run_id=None, so it only closed
    non-backtest trades. When the Dashboard showed backtest open trades
    (exclude_backtest=false with a completed run for today), Close All
    returned count=0 because it couldn't find the backtest trades.
    """

    @pytest.mark.asyncio
    async def test_close_all_closes_backtest_trades_when_toggled(self, client, test_data):
        """POST trades/close-all?exclude_backtest=false closes backtest open trades."""
        # Use PT date to match the endpoint's timezone (America/Los_Angeles)
        today = datetime.now(pytz.timezone("America/Los_Angeles")).strftime("%Y-%m-%d")
        run_id = await test_data.insert_backtest_run(date_start=today)

        await test_data.create_trade(
            direction="long",
            status="open",
            entry_price=6000.0,
            backtest_run_id=run_id,
            opened_at=datetime.now(timezone.utc),
        )
        await test_data.create_trade(
            direction="short",
            status="open",
            entry_price=6050.0,
            backtest_run_id=run_id,
            opened_at=datetime.now(timezone.utc),
        )

        response = await client.post("trades/close-all", params={"exclude_backtest": False})

        # Should succeed and close both backtest trades
        assert response.status_code in [200, 503]
        if response.status_code == 200:
            data = response.json()
            assert data["count"] == 2, f"Expected 2 backtest trades closed, got {data['count']}"


class TestUpdatePendingTrade:
    """Tests for PATCH /{trade_id}/pending endpoint.

    Regression tests for the 'multiple assignments to same column exit_settings'
    bug where sending None values for exit_settings fields generated duplicate
    SET exit_settings = ... clauses in the UPDATE query.
    """

    PENDING_ID = "c3d4e5f6-a7b8-9012-cdef-123456789012"

    # Post-migration 145: trades.quantity / limit_price / price_source dropped.
    # limit_price lives on keryx_orders.intended_price for the entry leg.
    INSERT_PENDING = """
        WITH inserted AS (
          INSERT INTO keryx_trades (id, opened_at, ticker, direction, entry_price, status,
              trading_account, manual,
              initial_quantity, remaining_quantity, exit_settings)
          VALUES
              ($1, NOW(), 'MNQ', 'long', 23000.00, 'pending', 'TestAccount',
               FALSE, 1, 1,
               '{"stop_loss": {"price": 22950.00, "initial": 50.0}, "take_profit": {"remainder": {"enabled": true, "points": 100.0}}}')
          RETURNING id, entry_price, initial_quantity
        ),
        brackets AS (
          INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
          SELECT id, 1, initial_quantity FROM inserted
          RETURNING id, trade_id
        )
        INSERT INTO keryx_orders
          (trade_id, bracket_id, order_role, order_type, intended_price, intended_quantity)
        SELECT b.trade_id, b.id, 'entry', 'LMT', i.entry_price, i.initial_quantity
        FROM brackets b JOIN inserted i ON i.id = b.trade_id
    """

    CLEANUP = "DELETE FROM keryx_trades WHERE id = $1"

    @pytest.mark.asyncio
    async def test_update_limit_price_only(self, client, db_pool):
        """PATCH trades/{id}/pending - updating only limit_price should not error.

        Regression: when only limit_price was sent, the None values for
        price_stop_loss and price_profit_target generated duplicate
        exit_settings assignments in SQL.

        Post-migration 145: limit_price lives on keryx_orders.intended_price
        for the entry leg; trades.entry_price is updated to match.
        """
        await db_pool.execute(self.INSERT_PENDING, self.PENDING_ID)
        try:
            response = await client.patch(
                f"trades/{self.PENDING_ID}/pending",
                json={"limit_price": 23034.00},
            )
            assert response.status_code == 200, (
                f"Expected 200, got {response.status_code}: {response.text}"
            )

            row = await db_pool.fetchrow(
                """
                SELECT t.entry_price,
                       (SELECT intended_price FROM keryx_orders
                        WHERE trade_id = t.id AND order_role = 'entry'
                        LIMIT 1) AS limit_price
                FROM keryx_trades t WHERE t.id = $1
                """,
                self.PENDING_ID,
            )
            assert float(row["limit_price"]) == 23034.00
            assert float(row["entry_price"]) == 23034.00
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID)

    @pytest.mark.asyncio
    async def test_update_stop_loss_only(self, client, db_pool):
        """PATCH trades/{id}/pending - updating only stop loss."""
        await db_pool.execute(self.INSERT_PENDING, self.PENDING_ID)
        try:
            response = await client.patch(
                f"trades/{self.PENDING_ID}/pending",
                json={"price_stop_loss": 22900.00},
            )
            assert response.status_code == 200, (
                f"Expected 200, got {response.status_code}: {response.text}"
            )

            trade = await db_pool.fetchrow(
                "SELECT exit_settings FROM keryx_trades WHERE id = $1",
                self.PENDING_ID,
            )
            es = (
                json.loads(trade["exit_settings"])
                if isinstance(trade["exit_settings"], str)
                else trade["exit_settings"]
            )
            assert float(es["stop_loss"]["price"]) == 22900.00
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID)

    @pytest.mark.asyncio
    async def test_update_stop_loss_and_profit_target(self, client, db_pool):
        """PATCH trades/{id}/pending - updating both exit_settings fields at once.

        Regression: two exit_settings JSONB fields generated duplicate column
        assignments. Now they're nested into a single jsonb_set expression.
        """
        await db_pool.execute(self.INSERT_PENDING, self.PENDING_ID)
        try:
            response = await client.patch(
                f"trades/{self.PENDING_ID}/pending",
                json={
                    "price_stop_loss": 22900.00,
                    "price_profit_target": 23200.00,
                },
            )
            assert response.status_code == 200, (
                f"Expected 200, got {response.status_code}: {response.text}"
            )

            trade = await db_pool.fetchrow(
                "SELECT exit_settings FROM keryx_trades WHERE id = $1",
                self.PENDING_ID,
            )
            es = (
                json.loads(trade["exit_settings"])
                if isinstance(trade["exit_settings"], str)
                else trade["exit_settings"]
            )
            assert float(es["stop_loss"]["price"]) == 22900.00
            assert float(es["take_profit"]["static_price"]) == 23200.00
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID)

    @pytest.mark.asyncio
    async def test_update_all_fields(self, client, db_pool):
        """PATCH trades/{id}/pending - updating limit_price + both exit_settings fields."""
        await db_pool.execute(self.INSERT_PENDING, self.PENDING_ID)
        try:
            response = await client.patch(
                f"trades/{self.PENDING_ID}/pending",
                json={
                    "limit_price": 23050.00,
                    "price_stop_loss": 22980.00,
                    "price_profit_target": 23150.00,
                },
            )
            assert response.status_code == 200, (
                f"Expected 200, got {response.status_code}: {response.text}"
            )

            row = await db_pool.fetchrow(
                """
                SELECT t.entry_price, t.exit_settings,
                       (SELECT intended_price FROM keryx_orders
                        WHERE trade_id = t.id AND order_role = 'entry'
                        LIMIT 1) AS limit_price
                FROM keryx_trades t WHERE t.id = $1
                """,
                self.PENDING_ID,
            )
            assert float(row["limit_price"]) == 23050.00
            assert float(row["entry_price"]) == 23050.00

            es = (
                json.loads(row["exit_settings"])
                if isinstance(row["exit_settings"], str)
                else row["exit_settings"]
            )
            assert float(es["stop_loss"]["price"]) == 22980.00
            assert float(es["take_profit"]["static_price"]) == 23150.00
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID)

    @pytest.mark.asyncio
    async def test_update_quantity_only(self, client, db_pool):
        """PATCH trades/{id}/pending - quantity writes initial_quantity and
        remaining_quantity (the legacy ``quantity`` column was dropped in
        migration 145).
        """
        await db_pool.execute(self.INSERT_PENDING, self.PENDING_ID)
        try:
            response = await client.patch(
                f"trades/{self.PENDING_ID}/pending",
                json={"quantity": 3},
            )
            assert response.status_code == 200, response.text

            trade = await db_pool.fetchrow(
                "SELECT initial_quantity, remaining_quantity FROM keryx_trades WHERE id = $1",
                self.PENDING_ID,
            )
            assert trade["initial_quantity"] == 3
            assert trade["remaining_quantity"] == 3
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID)

    @pytest.mark.asyncio
    async def test_update_targets_replaces_array(self, client, db_pool):
        """PATCH trades/{id}/pending - targets replaces exit_settings.targets array."""
        await db_pool.execute(self.INSERT_PENDING, self.PENDING_ID)
        try:
            response = await client.patch(
                f"trades/{self.PENDING_ID}/pending",
                json={
                    "targets": [
                        {"points": 10.0, "quantity": 1, "level": "tp1"},
                        {"points": 25.0, "quantity": 1, "level": "tp2"},
                    ],
                },
            )
            assert response.status_code == 200, response.text

            trade = await db_pool.fetchrow(
                "SELECT exit_settings FROM keryx_trades WHERE id = $1",
                self.PENDING_ID,
            )
            es = (
                json.loads(trade["exit_settings"])
                if isinstance(trade["exit_settings"], str)
                else trade["exit_settings"]
            )
            targets = es["targets"]
            assert len(targets) == 2
            assert targets[0]["points"] == 10.0
            assert targets[0]["quantity"] == 1
            assert targets[0]["level"] == "tp1"
            assert targets[0]["origin"] == "manual"
            assert targets[0]["status"] == "pending"
            assert targets[1]["points"] == 25.0
            assert targets[1]["level"] == "tp2"
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID)

    @pytest.mark.asyncio
    async def test_update_quantity_targets_and_stop_combined(self, client, db_pool):
        """PATCH trades/{id}/pending - quantity + targets + stop in one update."""
        await db_pool.execute(self.INSERT_PENDING, self.PENDING_ID)
        try:
            response = await client.patch(
                f"trades/{self.PENDING_ID}/pending",
                json={
                    "quantity": 2,
                    "price_stop_loss": 22900.00,
                    "targets": [
                        {"points": 15.0, "quantity": 2, "level": "custom"},
                    ],
                },
            )
            assert response.status_code == 200, response.text

            trade = await db_pool.fetchrow(
                "SELECT initial_quantity, exit_settings FROM keryx_trades WHERE id = $1",
                self.PENDING_ID,
            )
            assert trade["initial_quantity"] == 2
            es = (
                json.loads(trade["exit_settings"])
                if isinstance(trade["exit_settings"], str)
                else trade["exit_settings"]
            )
            assert float(es["stop_loss"]["price"]) == 22900.00
            assert len(es["targets"]) == 1
            assert es["targets"][0]["points"] == 15.0
            assert es["targets"][0]["quantity"] == 2
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID)

    @pytest.mark.asyncio
    async def test_update_no_fields_returns_error(self, client, db_pool):
        """PATCH trades/{id}/pending - empty body returns validation error."""
        await db_pool.execute(self.INSERT_PENDING, self.PENDING_ID)
        try:
            response = await client.patch(
                f"trades/{self.PENDING_ID}/pending",
                json={},
            )
            assert response.status_code == 400
        finally:
            await db_pool.execute(self.CLEANUP, self.PENDING_ID)

    @pytest.mark.asyncio
    async def test_update_nonexistent_pending_trade(self, client):
        """PATCH trades/{id}/pending - nonexistent trade returns 404."""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/pending",
            json={"limit_price": 23000.00},
        )
        assert response.status_code == 404
