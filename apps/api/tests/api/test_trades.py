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


class TestAlertsSourceFilter:
    """Pin /alerts profile-based source+ticker pair filter.

    The endpoint applies `_resolve_source_filter` from the active (or named)
    profile and only surfaces alerts whose (source, ticker) is in the
    profile's allowed pair set. Without this guardrail, a future profile
    schema change that silently dropped a source or ticker mapping could
    hide alerts (and AR cards) on the dashboard without anyone noticing.
    """

    PROFILE_NAME = "test_filter_mes_only"
    PROFILE_SETTINGS = json.dumps(
        {
            "position": {"ticker": "MES", "quantity": 1},
            "qualification": {"alert_types": {"fvgrev": {"enabled": True}}},
            "management": {
                "exit_settings": {"stop_loss": {"initial": 10.0}},
                "max_open_contracts_rth": 3,
            },
        }
    )

    @staticmethod
    async def _make_alert(db_pool, ticker, source, tag):
        alert_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (
              id, created_at, ticker, source, bias, price, tv_alert_message
            ) VALUES ($1, NOW(), $2, $3, 'bullish', 6000.00, $4)
            """,
            alert_id,
            ticker,
            source,
            f"{source}|{ticker}|bullish|6000|{tag}",
        )
        return alert_id

    @pytest.mark.asyncio
    async def test_alert_matching_profile_pair_is_surfaced(self, client, db_pool):
        # Profile allows ticker=MES → (FVGREV, MES) is in the filter set.
        await db_pool.execute(
            "INSERT INTO trading_profiles (name, settings) VALUES ($1, $2::jsonb) "
            "ON CONFLICT (name) DO UPDATE SET settings = EXCLUDED.settings",
            self.PROFILE_NAME,
            self.PROFILE_SETTINGS,
        )
        matching_id = await self._make_alert(db_pool, "MES", "FVGREV", "FILTER_TEST_MATCH")
        try:
            response = await client.get(
                f"alerts?alert_type=trade&limit=500&profile_name={self.PROFILE_NAME}"
            )
            assert response.status_code == 200, response.text[:400]
            data = response.json()

            ids = {a["id"] for a in data["items"]}
            assert str(matching_id) in ids, (
                f"alert with (MES, FVGREV) must surface when profile.ticker=MES; "
                f"got {len(data['items'])} alerts back"
            )
            # The endpoint reports which profile drove the filter.
            assert data.get("source_filter") is not None, (
                "source_filter must be populated when an explicit profile_name resolves; "
                f"got {data.get('source_filter')!r}"
            )
            assert data["source_filter"]["profile_name"] == self.PROFILE_NAME
            assert data["source_filter"]["from_backtest"] is False
        finally:
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", matching_id)
            await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", self.PROFILE_NAME)

    @pytest.mark.asyncio
    async def test_alert_with_ticker_outside_profile_is_filtered_out(self, client, db_pool):
        # Profile only allows MES → (FVGREV, MNQ) must NOT surface.
        await db_pool.execute(
            "INSERT INTO trading_profiles (name, settings) VALUES ($1, $2::jsonb) "
            "ON CONFLICT (name) DO UPDATE SET settings = EXCLUDED.settings",
            self.PROFILE_NAME,
            self.PROFILE_SETTINGS,
        )
        mismatched_id = await self._make_alert(db_pool, "MNQ", "FVGREV", "FILTER_TEST_MISMATCH")
        try:
            response = await client.get(
                f"alerts?alert_type=trade&limit=500&profile_name={self.PROFILE_NAME}"
            )
            assert response.status_code == 200, response.text[:400]
            ids = {a["id"] for a in response.json()["items"]}
            assert str(mismatched_id) not in ids, (
                "alert with (MNQ, FVGREV) must be filtered out when profile only allows "
                f"MES; got {len(response.json()['items'])} alerts back including the "
                "mismatched one — the profile source filter is broken."
            )
        finally:
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", mismatched_id)
            await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", self.PROFILE_NAME)

    @pytest.mark.asyncio
    async def test_spx_0dte_pairs_always_surface(self, client, db_pool):
        """SPX 0DTE sources (SPX_0DTE_REV_CROSS / SPX_0DTE_REV_DIV, SPX) are unioned
        into every profile's pair set — they bypass profile ticker filtering
        because they're cross-ticker informational alerts."""
        await db_pool.execute(
            "INSERT INTO trading_profiles (name, settings) VALUES ($1, $2::jsonb) "
            "ON CONFLICT (name) DO UPDATE SET settings = EXCLUDED.settings",
            self.PROFILE_NAME,
            self.PROFILE_SETTINGS,
        )
        spx_id = await self._make_alert(db_pool, "SPX", "SPX_0DTE_REV_CROSS", "FILTER_TEST_SPX")
        try:
            response = await client.get(
                f"alerts?alert_type=trade&limit=500&profile_name={self.PROFILE_NAME}"
            )
            assert response.status_code == 200
            ids = {a["id"] for a in response.json()["items"]}
            assert str(spx_id) in ids, (
                f"SPX 0DTE alerts must surface regardless of profile ticker (MES profile "
                f"should still see SPX_0DTE_REV_CROSS/SPX alerts via the _SPX_0DTE_PAIRS "
                f"union); got {len(response.json()['items'])} alerts back without ours."
            )
        finally:
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", spx_id)
            await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", self.PROFILE_NAME)


class TestApprovePendingApproval:
    """End-to-end tests for POST /trades/{id}/approve.

    We exercise the live API surface so the route, transformer, repo, and
    state-service interplay are all covered together. IBKR is not connected
    in the test stack — broker placement will fail at engine layer with a
    502, and the rollback path must leave the trade row in pending_approval
    so the operator can retry (the central invariant of this flow).

    Cleanup is per-test (UUID per test) so failures don't leak rows.
    """

    INSERT_PA = """
        INSERT INTO keryx_trades (
          id, opened_at, ticker, direction, entry_price, status,
          trading_account, manual, initial_quantity, remaining_quantity,
          exit_settings
        ) VALUES (
          $1, $2, 'MNQ', 'long', 21450.00, 'pending_approval',
          'TestAR', FALSE, 2, 2,
          '{"stop_loss": {"price": 21400.00, "initial": 50.0},
            "targets": [
              {"points": 10.0, "quantity": 1, "level": "custom", "origin": "manual", "status": "pending"},
              {"points": 25.0, "quantity": 1, "level": "custom", "origin": "manual", "status": "pending"}
            ]}'
        )
    """
    CLEANUP = "DELETE FROM keryx_trades WHERE id = $1"

    @pytest.mark.asyncio
    async def test_approve_nonexistent_trade_returns_404(self, client):
        fake_id = str(uuid4())
        response = await client.post(f"trades/{fake_id}/approve")
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_approve_invalid_uuid_returns_4xx(self, client):
        response = await client.post("trades/not-a-uuid/approve")
        assert response.status_code in (400, 422)

    @pytest.mark.asyncio
    async def test_approve_rejects_trade_not_in_pending_approval(self, client, db_pool):
        """A regular 'pending' trade should not be approvable."""
        trade_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
              id, opened_at, ticker, direction, entry_price, status,
              trading_account, initial_quantity, remaining_quantity
            ) VALUES ($1, NOW(), 'MNQ', 'long', 21450.00, 'pending',
                      'TestAR', 1, 1)
            """,
            trade_id,
        )
        try:
            response = await client.post(f"trades/{trade_id}/approve")
            # Not in pending_approval → 4xx (helper raises InvalidTradeOperationError)
            assert response.status_code in (400, 409, 422), (
                f"Expected 4xx for non-pending_approval trade, got {response.status_code}: "
                f"{response.text}"
            )
        finally:
            await db_pool.execute(self.CLEANUP, trade_id)

    @pytest.mark.asyncio
    async def test_approve_invalid_negative_limit_price_rejected(self, client, db_pool):
        trade_id = uuid4()
        await db_pool.execute(self.INSERT_PA, trade_id, in_session_now())
        try:
            response = await client.post(
                f"trades/{trade_id}/approve",
                json={"limit_price": -100},
            )
            assert response.status_code in (400, 422)
            # Row must still be pending_approval (validation aborted before mutation).
            row = await db_pool.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
            assert row["status"] == "pending_approval"
        finally:
            await db_pool.execute(self.CLEANUP, trade_id)

    @pytest.mark.asyncio
    async def test_approve_without_broker_rolls_back_to_pending_approval(self, client, db_pool):
        """Without IBKR connected, broker placement fails. The route must
        return 5xx AND leave the trade in 'pending_approval' so the operator
        can retry — NOT cancel it (manual-pending behavior)."""
        trade_id = uuid4()
        await db_pool.execute(self.INSERT_PA, trade_id, in_session_now())
        try:
            response = await client.post(f"trades/{trade_id}/approve")

            # In the test stack, no IBKR client is wired, so _place_broker_orders_for_trade
            # returns None → 502 with rollback. (If IBKR mock is wired, this becomes 200.)
            # Either way, the row must NOT be cancelled.
            row = await db_pool.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
            assert row is not None
            assert row["status"] in ("pending_approval", "pending"), (
                f"Approval failure must leave status as pending_approval or pending (success), "
                f"never cancelled; got {row['status']}. Response: {response.status_code} {response.text}"
            )
        finally:
            await db_pool.execute(self.CLEANUP, trade_id)

    @pytest.mark.asyncio
    async def test_cancel_pending_approval_succeeds(self, client, db_pool):
        """POST /trades/{id}/cancel must accept pending_approval trades
        (no broker brackets exist, so the broker-cancel branch is skipped).
        """
        trade_id = uuid4()
        await db_pool.execute(self.INSERT_PA, trade_id, in_session_now())
        try:
            response = await client.post(f"trades/{trade_id}/cancel")
            assert response.status_code == 200, (
                f"cancel on pending_approval should succeed; got {response.status_code}: "
                f"{response.text}"
            )
            row = await db_pool.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
            assert row["status"] == "cancelled"
        finally:
            await db_pool.execute(self.CLEANUP, trade_id)

    @pytest.mark.asyncio
    async def test_pending_approval_surfaces_alert_tvid_and_zone_tvid(self, client, db_pool):
        """The AR card must show Alert TVID and Zone TVID — same as an open
        trade card would — when the pending_approval row is linked to a
        trade alert. Manual pending orders (no trade_alert) continue to
        show neither.
        """
        alert_id = uuid4()
        qual_id = uuid4()
        trade_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (
              id, created_at, ticker, source, bias, price,
              tv_alert_message, alert_tvid, zone_tvid
            ) VALUES ($1, NOW(), 'MNQ', 'FVGREV', 'bullish', 21450.00,
                      'FVGREV|MNQ|bullish|21450|TEST_TVID', 'AR0042', 'ZN0042')
            """,
            alert_id,
        )
        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (
              id, trade_alert_id, qualification_details, created_at
            ) VALUES ($1, $2, '{"action":"trade"}'::jsonb, NOW())
            """,
            qual_id,
            alert_id,
        )
        await db_pool.execute(
            """
            INSERT INTO keryx_trades (
              id, opened_at, ticker, direction, entry_price, status,
              trading_account, initial_quantity, remaining_quantity,
              trade_alert_qualification_id
            ) VALUES ($1, $3, 'MNQ', 'long', 21450.00, 'pending_approval',
                      'TestAR', 1, 1, $2)
            """,
            trade_id,
            qual_id,
            in_session_now(),
        )
        try:
            response = await client.get("trades/pending")
            assert response.status_code == 200
            pending = response.json()["pending_trades"]
            ours = [p for p in pending if p["id"] == str(trade_id)]
            assert len(ours) == 1, (
                f"pending_approval trade {trade_id} not surfaced "
                f"({len(ours)} matches in {len(pending)} pending entries)"
            )
            trade = ours[0]
            assert trade.get("trade_alert") is not None, (
                "AR card payload must include trade_alert (the AlertCard parity invariant); "
                f"got {trade!r}"
            )
            assert trade["trade_alert"].get("tvid") == "AR0042", (
                f"Alert TVID must round-trip to the pending payload; "
                f"got tvid={trade['trade_alert'].get('tvid')!r}"
            )
            assert trade["trade_alert"].get("zone_tvid") == "ZN0042", (
                f"Zone TVID must round-trip to the pending payload; "
                f"got zone_tvid={trade['trade_alert'].get('zone_tvid')!r}"
            )
            assert trade["trade_alert"].get("source") == "FVGREV"
        finally:
            await db_pool.execute("DELETE FROM keryx_trades WHERE id=$1", trade_id)
            await db_pool.execute("DELETE FROM trade_alert_qualifications WHERE id=$1", qual_id)
            await db_pool.execute("DELETE FROM trade_alerts WHERE id=$1", alert_id)

    @pytest.mark.asyncio
    async def test_pending_approval_appears_in_pending_list(self, client, db_pool):
        """GET /trades/pending must include pending_approval rows so the
        dashboard can render the approval card."""
        trade_id = uuid4()
        await db_pool.execute(self.INSERT_PA, trade_id, in_session_now())
        try:
            response = await client.get("trades/pending")
            assert response.status_code == 200
            pending = response.json()["pending_trades"]
            # Find our trade in the list.
            matching = [p for p in pending if p["id"] == str(trade_id)]
            assert len(matching) == 1, (
                f"pending_approval trade {trade_id} not surfaced in /trades/pending; "
                f"got {len(matching)} matches across {len(pending)} pending entries"
            )
            ours = matching[0]
            assert ours["status"] == "pending_approval"
            # Proposed limit price must fall back to entry_price (no keryx_orders row).
            assert ours["limit_price"] is not None
            assert float(ours["limit_price"]) == 21450.00, (
                f"limit_price should fall back to entry_price (21450.00) for pending_approval; "
                f"got {ours['limit_price']}"
            )
        finally:
            await db_pool.execute(self.CLEANUP, trade_id)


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

        Regression: an earlier change unified the Dashboard's today path to always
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
