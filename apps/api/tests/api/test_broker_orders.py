"""API tests for IBKR order lifecycle endpoints.

GET /broker/orders?date=...           — all orders for a date (PT)
GET /broker/orders/by-trade/{trade_id} — orders linked to a single trade
POST /broker/orders/sync               — re-fetch from IBKR (smoke: empty/connect path)
"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest


async def _insert_order(
    db_pool,
    *,
    perm_id: int,
    order_id: int,
    trade_id=None,
    ticker: str = "MNQ",
    contract_ticker: str = "MNQM6",
    action: str = "BUY",
    order_type: str = "LMT",
    quantity: float = 1.0,
    limit_price: float | None = 6000.0,
    aux_price: float | None = None,
    oca_group: str | None = None,
    oca_type: int | None = None,
    parent_order_id: int | None = None,
    status: str = "Submitted",
    filled_qty: float = 0.0,
    remaining_qty: float = 1.0,
    avg_fill_price: float | None = None,
    submitted_at: datetime | None = None,
):
    """Insert a trade_orders_ibkr row directly for endpoint tests."""
    when = submitted_at or datetime(2026, 5, 5, 16, 30, tzinfo=timezone.utc)
    await db_pool.execute(
        """
        INSERT INTO trade_orders_ibkr (
            perm_id, order_id, trade_id, ticker, contract_ticker,
            action, order_type, quantity, limit_price, aux_price,
            tif, oca_group, oca_type, parent_order_id, transmit, outside_rth,
            status, filled_qty, remaining_qty, avg_fill_price,
            submitted_at, last_status_at
        ) VALUES (
            $1, $2, $3::uuid, $4, $5,
            $6, $7, $8, $9, $10,
            'DAY', $11, $12, $13, true, false,
            $14, $15, $16, $17,
            $18, $18
        )
        """,
        perm_id,
        order_id,
        trade_id,
        ticker,
        contract_ticker,
        action,
        order_type,
        Decimal(str(quantity)),
        Decimal(str(limit_price)) if limit_price is not None else None,
        Decimal(str(aux_price)) if aux_price is not None else None,
        oca_group,
        oca_type,
        parent_order_id,
        status,
        Decimal(str(filled_qty)),
        Decimal(str(remaining_qty)),
        Decimal(str(avg_fill_price)) if avg_fill_price is not None else None,
        when,
    )


class TestBrokerOrdersByDate:
    """GET /broker/orders?date=..."""

    @pytest.mark.asyncio
    async def test_returns_empty_for_date_with_no_orders(self, client):
        response = await client.get("broker/orders", params={"date": "2099-01-01"})
        assert response.status_code == 200
        data = response.json()
        assert data["date"] == "2099-01-01"
        assert data["orders"] == []
        assert data["count"] == 0

    @pytest.mark.asyncio
    async def test_missing_date_returns_422(self, client):
        response = await client.get("broker/orders")
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_returns_orders_for_date(self, client, db_pool):
        """Orders submitted on the target PT date are returned."""
        perm_id = 91_000_001
        await _insert_order(
            db_pool,
            perm_id=perm_id,
            order_id=8_000_001,
            ticker="MNQ",
            order_type="LMT",
            limit_price=6000.0,
            submitted_at=datetime(2026, 5, 5, 16, 30, tzinfo=timezone.utc),  # 9:30 AM PT
        )
        try:
            response = await client.get("broker/orders", params={"date": "2026-05-05"})
            assert response.status_code == 200
            data = response.json()
            ours = next((o for o in data["orders"] if o["perm_id"] == perm_id), None)
            assert ours is not None
            assert ours["order_id"] == 8_000_001
            assert ours["ticker"] == "MNQ"
            assert ours["order_type"] == "LMT"
            assert ours["limit_price"] == 6000.0
            assert ours["status"] == "Submitted"
            assert ours["trade_id"] is None
        finally:
            await db_pool.execute("DELETE FROM trade_orders_ibkr WHERE perm_id = $1", perm_id)

    @pytest.mark.asyncio
    async def test_filters_other_pt_dates(self, client, db_pool):
        """An order submitted on a different PT date is excluded."""
        perm_id = 91_000_002
        await _insert_order(
            db_pool,
            perm_id=perm_id,
            order_id=8_000_002,
            submitted_at=datetime(2026, 5, 7, 16, 30, tzinfo=timezone.utc),
        )
        try:
            response = await client.get("broker/orders", params={"date": "2026-05-05"})
            assert response.status_code == 200
            perm_ids = {o["perm_id"] for o in response.json()["orders"]}
            assert perm_id not in perm_ids
        finally:
            await db_pool.execute("DELETE FROM trade_orders_ibkr WHERE perm_id = $1", perm_id)


class TestBrokerOrdersByTrade:
    """GET /broker/orders/by-trade/{trade_id}"""

    @pytest.mark.asyncio
    async def test_returns_orders_for_trade(self, client, test_data, db_pool):
        """Linked orders surface in by-trade response, ordered by submitted_at ASC."""
        trade_id = await test_data.create_trade()

        perm_ids = [91_001_001, 91_001_002, 91_001_003]
        # Insert in reverse order to verify sort.
        await _insert_order(
            db_pool,
            perm_id=perm_ids[2],
            order_id=8_001_003,
            trade_id=trade_id,
            submitted_at=datetime(2026, 5, 5, 16, 30, 10, tzinfo=timezone.utc),
        )
        await _insert_order(
            db_pool,
            perm_id=perm_ids[0],
            order_id=8_001_001,
            trade_id=trade_id,
            submitted_at=datetime(2026, 5, 5, 16, 30, 0, tzinfo=timezone.utc),
        )
        await _insert_order(
            db_pool,
            perm_id=perm_ids[1],
            order_id=8_001_002,
            trade_id=trade_id,
            submitted_at=datetime(2026, 5, 5, 16, 30, 5, tzinfo=timezone.utc),
        )

        try:
            response = await client.get(f"broker/orders/by-trade/{trade_id}")
            assert response.status_code == 200
            data = response.json()
            assert data["trade_id"] == trade_id
            assert data["count"] == 3
            returned_perm_ids = [o["perm_id"] for o in data["orders"]]
            assert returned_perm_ids == perm_ids  # ASC by submitted_at
        finally:
            await db_pool.execute(
                "DELETE FROM trade_orders_ibkr WHERE perm_id = ANY($1::bigint[])",
                perm_ids,
            )

    @pytest.mark.asyncio
    async def test_returns_empty_for_trade_with_no_orders(self, client, test_data):
        trade_id = await test_data.create_trade()
        response = await client.get(f"broker/orders/by-trade/{trade_id}")
        assert response.status_code == 200
        data = response.json()
        assert data["trade_id"] == trade_id
        assert data["orders"] == []
        assert data["count"] == 0

    @pytest.mark.asyncio
    async def test_invalid_uuid_returns_error(self, client):
        response = await client.get("broker/orders/by-trade/not-a-uuid")
        assert response.status_code in (400, 422)


class TestBrokerOrdersSync:
    """POST /broker/orders/sync — smoke test for the no-IBKR-connected path."""

    @pytest.mark.asyncio
    async def test_sync_returns_zero_when_no_ibkr(self, client):
        """Test container has no IBKR Gateway → sync returns synced=0, no error."""
        response = await client.post("broker/orders/sync")
        assert response.status_code == 200
        data = response.json()
        assert "synced" in data
        assert data["synced"] == 0
