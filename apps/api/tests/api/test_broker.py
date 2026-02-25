"""
API tests for broker endpoints (IBKR executions and daily P&L).

Tests GET /trades/{id}/executions (per-trade fills),
GET /broker/executions (day-level fills),
and GET /broker/daily-pnl (aggregated P&L).
"""

from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest


class TestTradeExecutionsEndpoint:
    """Tests for GET /trades/{trade_id}/executions."""

    @pytest.mark.asyncio
    async def test_returns_empty_for_trade_with_no_fills(self, client, test_data):
        """Existing trade with no IBKR fills returns empty executions list."""
        trade_id = await test_data.create_trade()

        response = await client.get(f"trades/{trade_id}/executions")
        assert response.status_code == 200

        data = response.json()
        assert data["trade_id"] == trade_id
        assert data["executions"] == []

    @pytest.mark.asyncio
    async def test_404_for_nonexistent_trade(self, client):
        """Nonexistent trade_id returns 404."""
        fake_id = str(uuid4())
        response = await client.get(f"trades/{fake_id}/executions")
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_invalid_uuid_returns_error(self, client):
        """Invalid trade_id format returns 400 or 422."""
        response = await client.get("trades/not-a-uuid/executions")
        assert response.status_code in (400, 422)

    @pytest.mark.asyncio
    async def test_returns_executions_with_correct_structure(self, client, test_data, db_pool):
        """Trade with IBKR fills returns execution records with correct fields."""
        trade_id = await test_data.create_trade()

        # Insert execution directly into DB
        exec_id = f"api-exec-{uuid4().hex[:8]}"
        await db_pool.execute(
            """
            INSERT INTO trade_executions_ibkr (
                trade_id, exec_id, order_id, perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, commission, realized_pnl, executed_at
            ) VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
            """,
            trade_id,
            exec_id,
            101,
            201,
            "DU12345",
            "MES",
            "BUY",
            Decimal("1.00"),
            Decimal("6050.2500"),
            Decimal("6050.2500"),
            Decimal("1.00"),
            "CME",
            Decimal("2.5000"),
            Decimal("125.0000"),
            datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
        )

        try:
            response = await client.get(f"trades/{trade_id}/executions")
            assert response.status_code == 200

            data = response.json()
            assert data["trade_id"] == trade_id
            assert len(data["executions"]) == 1

            ex = data["executions"][0]
            assert ex["exec_id"] == exec_id
            assert ex["order_id"] == 101
            assert ex["trade_id"] == trade_id
            assert ex["ticker"] == "MES"
            assert ex["side"] == "BUY"
            assert ex["quantity"] == 1.0
            assert ex["price"] == 6050.25
            assert ex["avg_price"] == 6050.25
            assert ex["exchange"] == "CME"
            assert ex["commission"] == 2.50
            assert ex["realized_pnl"] == 125.0
            assert "executed_at" in ex

            # Verify numeric types (not strings from Decimal)
            assert isinstance(ex["quantity"], (int, float))
            assert isinstance(ex["price"], (int, float))
            assert isinstance(ex["commission"], (int, float))
        finally:
            await db_pool.execute("DELETE FROM trade_executions_ibkr WHERE exec_id = $1", exec_id)

    @pytest.mark.asyncio
    async def test_returns_multiple_fills_ordered(self, client, test_data, db_pool):
        """Multiple fills for same trade are returned in chronological order."""
        trade_id = await test_data.create_trade()

        exec_ids = [f"multi-exec-{i}-{uuid4().hex[:6]}" for i in range(3)]

        # Insert in reverse order to verify ordering
        for i, exec_id in enumerate(reversed(exec_ids)):
            await db_pool.execute(
                """
                INSERT INTO trade_executions_ibkr (
                    trade_id, exec_id, order_id, perm_id, acct_number,
                    ticker, side, quantity, price, avg_price, cum_qty,
                    exchange, executed_at
                ) VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
                """,
                trade_id,
                exec_id,
                100 + i,
                200 + i,
                "DU12345",
                "MES",
                "BUY",
                Decimal("1.00"),
                Decimal("6050.0000"),
                Decimal("6050.0000"),
                Decimal("1.00"),
                "CME",
                # Reverse timestamps: exec_ids[2] gets earliest time
                datetime(2026, 2, 10, 15 - i, 0, 0, tzinfo=timezone.utc),
            )

        try:
            response = await client.get(f"trades/{trade_id}/executions")
            assert response.status_code == 200

            data = response.json()
            assert len(data["executions"]) == 3

            # Should be ordered by executed_at ASC
            times = [ex["executed_at"] for ex in data["executions"]]
            assert times == sorted(times), "Executions should be ordered chronologically"
        finally:
            for exec_id in exec_ids:
                await db_pool.execute(
                    "DELETE FROM trade_executions_ibkr WHERE exec_id = $1", exec_id
                )


class TestBrokerExecutionsEndpoint:
    """Tests for GET /broker/executions?date=...&ticker=..."""

    @pytest.mark.asyncio
    async def test_returns_empty_for_date_with_no_fills(self, client):
        """Date with no fills returns empty list and count=0."""
        response = await client.get(
            "broker/executions",
            params={"date": "2099-01-01", "ticker": "MES"},
        )
        assert response.status_code == 200

        data = response.json()
        assert data["date"] == "2099-01-01"
        assert data["ticker"] == "MES"
        assert data["executions"] == []
        assert data["count"] == 0

    @pytest.mark.asyncio
    async def test_missing_ticker_returns_422(self, client):
        """Missing required ticker param returns validation error."""
        response = await client.get(
            "broker/executions",
            params={"date": "2026-02-10"},
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_missing_date_returns_422(self, client):
        """Missing required date param returns validation error."""
        response = await client.get(
            "broker/executions",
            params={"ticker": "MES"},
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_returns_fills_for_date(self, client, db_pool):
        """Fills for the requested date and ticker are returned."""
        exec_id = f"broker-date-{uuid4().hex[:8]}"

        await db_pool.execute(
            """
            INSERT INTO trade_executions_ibkr (
                exec_id, order_id, perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, executed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            """,
            exec_id,
            500,
            600,
            "DU12345",
            "MES",
            "SELL",
            Decimal("2.00"),
            Decimal("6075.5000"),
            Decimal("6075.5000"),
            Decimal("2.00"),
            "GLOBEX",
            datetime(2026, 2, 10, 18, 0, 0, tzinfo=timezone.utc),
        )

        try:
            response = await client.get(
                "broker/executions",
                params={"date": "2026-02-10", "ticker": "MES"},
            )
            assert response.status_code == 200

            data = response.json()
            assert data["count"] >= 1

            # Find our fill in the results
            our_fill = next((ex for ex in data["executions"] if ex["exec_id"] == exec_id), None)
            assert our_fill is not None, f"Expected fill {exec_id} not found in results"
            assert our_fill["side"] == "SELL"
            assert our_fill["quantity"] == 2.0
            assert our_fill["price"] == 6075.50
            assert our_fill["exchange"] == "GLOBEX"
            assert our_fill["trade_id"] is None  # Orphan fill
        finally:
            await db_pool.execute("DELETE FROM trade_executions_ibkr WHERE exec_id = $1", exec_id)

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, client, db_pool):
        """Fills for a different ticker are not returned."""
        exec_id_mes = f"ticker-mes-{uuid4().hex[:8]}"
        exec_id_mnq = f"ticker-mnq-{uuid4().hex[:8]}"
        ts = datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc)

        for exec_id, ticker in [(exec_id_mes, "MES"), (exec_id_mnq, "MNQ")]:
            await db_pool.execute(
                """
                INSERT INTO trade_executions_ibkr (
                    exec_id, order_id, perm_id, acct_number,
                    ticker, side, quantity, price, avg_price, cum_qty,
                    exchange, executed_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                """,
                exec_id,
                400,
                500,
                "DU12345",
                ticker,
                "BUY",
                Decimal("1.00"),
                Decimal("6000.0000"),
                Decimal("6000.0000"),
                Decimal("1.00"),
                "CME",
                ts,
            )

        try:
            response = await client.get(
                "broker/executions",
                params={"date": "2026-02-10", "ticker": "MES"},
            )
            assert response.status_code == 200

            data = response.json()
            tickers_returned = {ex["ticker"] for ex in data["executions"]}
            assert "MNQ" not in tickers_returned, (
                "Should not return MNQ fills when filtering for MES"
            )
        finally:
            await db_pool.execute(
                "DELETE FROM trade_executions_ibkr WHERE exec_id = ANY($1::text[])",
                [exec_id_mes, exec_id_mnq],
            )

    @pytest.mark.asyncio
    async def test_response_structure(self, client):
        """Response has the expected wrapper fields."""
        response = await client.get(
            "broker/executions",
            params={"date": "2026-02-10", "ticker": "MES"},
        )
        assert response.status_code == 200

        data = response.json()
        assert "date" in data
        assert "ticker" in data
        assert "executions" in data
        assert "count" in data
        assert isinstance(data["executions"], list)
        assert isinstance(data["count"], int)
        assert data["count"] == len(data["executions"])

    @pytest.mark.asyncio
    async def test_orphan_fill_has_null_trade_id(self, client, db_pool):
        """Fills without a linked Keryx trade have trade_id=null."""
        exec_id = f"orphan-{uuid4().hex[:8]}"

        await db_pool.execute(
            """
            INSERT INTO trade_executions_ibkr (
                exec_id, order_id, perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, executed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            """,
            exec_id,
            700,
            800,
            "DU12345",
            "MES",
            "BUY",
            Decimal("1.00"),
            Decimal("6000.0000"),
            Decimal("6000.0000"),
            Decimal("1.00"),
            "CME",
            datetime(2026, 2, 10, 17, 0, 0, tzinfo=timezone.utc),
        )

        try:
            response = await client.get(
                "broker/executions",
                params={"date": "2026-02-10", "ticker": "MES"},
            )
            assert response.status_code == 200

            data = response.json()
            our_fill = next((ex for ex in data["executions"] if ex["exec_id"] == exec_id), None)
            assert our_fill is not None
            assert our_fill["trade_id"] is None
        finally:
            await db_pool.execute("DELETE FROM trade_executions_ibkr WHERE exec_id = $1", exec_id)


class TestBrokerDailyPnlEndpoint:
    """Tests for GET /broker/daily-pnl?date=...&ticker=..."""

    @pytest.mark.asyncio
    async def test_returns_zeros_for_date_with_no_fills(self, client):
        """Date with no fills returns zero P&L."""
        response = await client.get(
            "broker/daily-pnl",
            params={"date": "2099-01-01", "ticker": "MES"},
        )
        assert response.status_code == 200

        data = response.json()
        assert data["date"] == "2099-01-01"
        assert data["ticker"] == "MES"
        assert data["realized_pnl"] == 0.0
        assert data["commission"] == 0.0
        assert data["net_pnl"] == 0.0
        assert data["points"] == 0.0
        assert data["unlinked_fill_count"] == 0

    @pytest.mark.asyncio
    async def test_missing_ticker_returns_422(self, client):
        """Missing required ticker param returns validation error."""
        response = await client.get(
            "broker/daily-pnl",
            params={"date": "2026-02-10"},
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_missing_date_returns_422(self, client):
        """Missing required date param returns validation error."""
        response = await client.get(
            "broker/daily-pnl",
            params={"ticker": "MES"},
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_response_structure(self, client):
        """Response has all expected fields with correct types."""
        response = await client.get(
            "broker/daily-pnl",
            params={"date": "2026-02-10", "ticker": "MES"},
        )
        assert response.status_code == 200

        data = response.json()
        assert "date" in data
        assert "ticker" in data
        assert "realized_pnl" in data
        assert "commission" in data
        assert "net_pnl" in data
        assert "points" in data
        assert "unlinked_fill_count" in data
        assert isinstance(data["realized_pnl"], (int, float))
        assert isinstance(data["commission"], (int, float))
        assert isinstance(data["net_pnl"], (int, float))
        assert isinstance(data["points"], (int, float))
        assert isinstance(data["unlinked_fill_count"], int)

    @pytest.mark.asyncio
    async def test_aggregates_pnl_from_fills(self, client, db_pool):
        """Fills with realized_pnl and commission are summed correctly."""
        exec_ids = [f"pnl-api-{uuid4().hex[:8]}" for _ in range(2)]

        await db_pool.execute(
            """
            INSERT INTO trade_executions_ibkr (
                exec_id, order_id, perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, commission, realized_pnl, executed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            """,
            exec_ids[0],
            100,
            200,
            "DU12345",
            "MES",
            "SELL",
            Decimal("1.00"),
            Decimal("6060.0000"),
            Decimal("6060.0000"),
            Decimal("1.00"),
            "CME",
            Decimal("2.5000"),
            Decimal("125.0000"),
            datetime(2026, 2, 10, 18, 0, 0, tzinfo=timezone.utc),
        )
        await db_pool.execute(
            """
            INSERT INTO trade_executions_ibkr (
                exec_id, order_id, perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, commission, realized_pnl, executed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            """,
            exec_ids[1],
            101,
            201,
            "DU12345",
            "MES",
            "SELL",
            Decimal("1.00"),
            Decimal("6070.0000"),
            Decimal("6070.0000"),
            Decimal("1.00"),
            "CME",
            Decimal("2.5000"),
            Decimal("-50.0000"),
            datetime(2026, 2, 10, 19, 0, 0, tzinfo=timezone.utc),
        )

        try:
            response = await client.get(
                "broker/daily-pnl",
                params={"date": "2026-02-10", "ticker": "MES"},
            )
            assert response.status_code == 200

            data = response.json()
            # realized_pnl: 125 + (-50) = 75
            assert data["realized_pnl"] == 75.0
            # commission: 2.5 + 2.5 = 5.0
            assert data["commission"] == 5.0
            # net_pnl: 75 - 5 = 70
            assert data["net_pnl"] == 70.0
            # MES multiplier is 5, so points = 70 / 5 = 14.0
            assert data["points"] == 14.0
        finally:
            await db_pool.execute(
                "DELETE FROM trade_executions_ibkr WHERE exec_id = ANY($1::text[])",
                exec_ids,
            )

    @pytest.mark.asyncio
    async def test_unlinked_fill_count_with_orphan_fills(self, client, db_pool):
        """Fills without trade_id are counted as unlinked."""
        exec_ids = [f"unlinked-api-{uuid4().hex[:8]}" for _ in range(3)]

        for i, exec_id in enumerate(exec_ids):
            await db_pool.execute(
                """
                INSERT INTO trade_executions_ibkr (
                    exec_id, order_id, perm_id, acct_number,
                    ticker, side, quantity, price, avg_price, cum_qty,
                    exchange, executed_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                """,
                exec_id,
                300 + i,
                400 + i,
                "DU12345",
                "MES",
                "BUY",
                Decimal("1.00"),
                Decimal("6000.0000"),
                Decimal("6000.0000"),
                Decimal("1.00"),
                "CME",
                datetime(2026, 2, 10, 15 + i, 0, 0, tzinfo=timezone.utc),
            )

        try:
            response = await client.get(
                "broker/daily-pnl",
                params={"date": "2026-02-10", "ticker": "MES"},
            )
            assert response.status_code == 200

            data = response.json()
            assert data["unlinked_fill_count"] >= 3
        finally:
            await db_pool.execute(
                "DELETE FROM trade_executions_ibkr WHERE exec_id = ANY($1::text[])",
                exec_ids,
            )

    @pytest.mark.asyncio
    async def test_linked_fill_does_not_increase_unlinked_count(self, client, test_data, db_pool):
        """Adding a linked fill does not increase unlinked_fill_count."""
        # Get baseline unlinked count on a far-future date (no existing data)
        baseline_resp = await client.get(
            "broker/daily-pnl",
            params={"date": "2098-06-15", "ticker": "MES"},
        )
        assert baseline_resp.status_code == 200
        baseline_count = baseline_resp.json()["unlinked_fill_count"]
        assert baseline_count == 0

        # Add a linked fill
        trade_id = await test_data.create_trade()
        exec_id = f"linked-api-{uuid4().hex[:8]}"
        await db_pool.execute(
            """
            INSERT INTO trade_executions_ibkr (
                trade_id, exec_id, order_id, perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, executed_at
            ) VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
            """,
            trade_id,
            exec_id,
            500,
            600,
            "DU12345",
            "MES",
            "BUY",
            Decimal("1.00"),
            Decimal("6000.0000"),
            Decimal("6000.0000"),
            Decimal("1.00"),
            "CME",
            datetime(2098, 6, 15, 15, 0, 0, tzinfo=timezone.utc),
        )

        try:
            response = await client.get(
                "broker/daily-pnl",
                params={"date": "2098-06-15", "ticker": "MES"},
            )
            assert response.status_code == 200
            assert response.json()["unlinked_fill_count"] == 0, (
                "Linked fill should not increase unlinked count"
            )
        finally:
            await db_pool.execute("DELETE FROM trade_executions_ibkr WHERE exec_id = $1", exec_id)

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, client, db_pool):
        """Only fills for the requested ticker are included in P&L."""
        exec_id_mes = f"ticker-pnl-mes-{uuid4().hex[:8]}"
        exec_id_mnq = f"ticker-pnl-mnq-{uuid4().hex[:8]}"
        ts = datetime(2026, 2, 10, 18, 0, 0, tzinfo=timezone.utc)

        for exec_id, ticker, pnl in [(exec_id_mes, "MES", 100.0), (exec_id_mnq, "MNQ", 999.0)]:
            await db_pool.execute(
                """
                INSERT INTO trade_executions_ibkr (
                    exec_id, order_id, perm_id, acct_number,
                    ticker, side, quantity, price, avg_price, cum_qty,
                    exchange, realized_pnl, commission, executed_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
                """,
                exec_id,
                100,
                200,
                "DU12345",
                ticker,
                "SELL",
                Decimal("1.00"),
                Decimal("6000.0000"),
                Decimal("6000.0000"),
                Decimal("1.00"),
                "CME",
                Decimal(str(pnl)),
                Decimal("2.0000"),
                ts,
            )

        try:
            response = await client.get(
                "broker/daily-pnl",
                params={"date": "2026-02-10", "ticker": "MES"},
            )
            assert response.status_code == 200

            data = response.json()
            # Should NOT include MNQ's 999.0 pnl
            assert data["realized_pnl"] < 999.0
        finally:
            await db_pool.execute(
                "DELETE FROM trade_executions_ibkr WHERE exec_id = ANY($1::text[])",
                [exec_id_mes, exec_id_mnq],
            )
