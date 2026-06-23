"""
Trade lifecycle integration tests.

Tests complete workflows from trade creation through closing,
using real database fixtures for reliable test data.
"""

import json

import pytest


class TestTradeLifecycle:
    """Tests for complete trade lifecycle workflows."""

    @pytest.mark.asyncio
    async def test_trade_appears_in_open_positions(self, client, test_trade):
        """Verify a created trade appears in GET /trades/open."""
        response = await client.get("trades/open")

        assert response.status_code == 200
        data = response.json()
        trade_ids = [t["id"] for t in data["trades"]]
        assert test_trade in trade_ids

    @pytest.mark.asyncio
    async def test_update_price_stop_loss_on_real_trade(self, client, test_trade):
        """PATCH trades/{id}/price-stop-loss on a real trade."""
        response = await client.patch(
            f"trades/{test_trade}/price-stop-loss", json={"price_stop_loss": 5950.0}
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["trade_id"] == test_trade
        assert data["new_value"] == 5950.0

    @pytest.mark.asyncio
    async def test_update_price_profit_target_on_real_trade(self, client, test_trade):
        """PATCH trades/{id}/price-profit-target on a real trade."""
        response = await client.patch(
            f"trades/{test_trade}/price-profit-target", json={"price_profit_target": 6100.0}
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["trade_id"] == test_trade
        assert data["new_value"] == 6100.0

    @pytest.mark.asyncio
    async def test_close_real_trade(self, client, test_trade):
        """POST trades/{id}/close on a real trade."""
        response = await client.post(f"trades/{test_trade}/close")

        # May succeed (200), or fail (503) if price/options provider unavailable
        assert response.status_code in [200, 503]
        data = response.json()
        # Either success or error
        assert "status" in data or "error" in data

    @pytest.mark.asyncio
    async def test_trade_appears_in_positions(self, client, test_trade):
        """Verify trade appears in GET /trades/open."""
        response = await client.get("trades/open")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()

        if response.status_code == 200 and "error" not in data:
            # Trade should be in positions
            position_ids = [p["id"] for p in data.get("trades", [])]
            assert test_trade in position_ids


class TestTradeModificationSequence:
    """Tests for sequential trade modifications."""

    @pytest.mark.asyncio
    async def test_multiple_price_stop_loss_updates(self, client, test_trade):
        """Update price stop loss multiple times."""
        for price in [5950.0, 5960.0, 5940.0]:
            response = await client.patch(
                f"trades/{test_trade}/price-stop-loss", json={"price_stop_loss": price}
            )
            assert response.status_code == 200
            assert response.json()["new_value"] == price


class TestStopLossPrice:
    """Tests for stop loss price storage and display.

    The stop loss endpoint stores an absolute price in exit_settings
    so the exact user-entered price is preserved for display and monitoring.
    """

    @pytest.mark.asyncio
    async def test_stop_stores_price(self, client, test_trade):
        """Setting stop should store price in exit_settings JSONB."""
        # Test trade: entry=5995.0, direction=long
        stop_price = 5970.0
        response = await client.patch(
            f"trades/{test_trade}/price-stop-loss",
            json={"price_stop_loss": stop_price},
        )
        assert response.status_code == 200
        assert response.json()["new_value"] == stop_price

        # Verify the position shows the exact stop price
        positions = await client.get("trades/open")
        assert positions.status_code == 200
        trade = next(t for t in positions.json()["trades"] if t["id"] == test_trade)
        assert trade["stop"]["price"] == stop_price

    @pytest.mark.asyncio
    async def test_stop_displayed_matches_user_input(self, client, test_trade):
        """The displayed stop must match exactly what the user entered."""
        # Set stop at 5980.25 (valid MES tick)
        stop_price = 5980.25
        await client.patch(
            f"trades/{test_trade}/price-stop-loss",
            json={"price_stop_loss": stop_price},
        )

        positions = await client.get("trades/open")
        trade = next(t for t in positions.json()["trades"] if t["id"] == test_trade)
        assert trade["stop"]["price"] == stop_price

    @pytest.mark.asyncio
    async def test_stop_previous_value(self, client, test_trade):
        """Second stop update should report previous value from price."""
        # Set first stop
        await client.patch(
            f"trades/{test_trade}/price-stop-loss",
            json={"price_stop_loss": 5970.0},
        )

        # Set second stop — previous should be the first stop's exact price
        response = await client.patch(
            f"trades/{test_trade}/price-stop-loss",
            json={"price_stop_loss": 5960.0},
        )
        data = response.json()
        assert data["previous"] == 5970.0
        assert data["new_value"] == 5960.0


class TestAlertToTradeFlow:
    """Tests for alert creation and trading flow."""

    @pytest.mark.asyncio
    async def test_alert_appears_in_alerts(self, client, test_alert):
        """Verify created alert appears in GET /alerts."""
        response = await client.get("alerts", params={"limit": 100})

        assert response.status_code == 200
        data = response.json()
        # Response is now wrapped with items/count
        alert_ids = [a["id"] for a in data["items"]]
        assert test_alert in alert_ids


class TestMultipleTradesLifecycle:
    """Tests for managing multiple trades."""

    @pytest.mark.asyncio
    async def test_create_multiple_trades(self, client, test_data):
        """Create and verify multiple trades."""
        trade_ids = []
        for direction in ["long", "short", "long"]:
            trade_id = await test_data.create_trade(direction=direction)
            trade_ids.append(trade_id)

        # Verify all trades appear
        response = await client.get("trades/open")
        assert response.status_code == 200
        data = response.json()
        open_trade_ids = [t["id"] for t in data["trades"]]

        for trade_id in trade_ids:
            assert trade_id in open_trade_ids

    @pytest.mark.asyncio
    async def test_close_all_trades(self, client, test_data):
        """Create trades and close all."""
        # Create some trades
        for _ in range(2):
            await test_data.create_trade()

        # Close all - may succeed (200) or fail (503) if no price available
        response = await client.post("trades/close-all")
        assert response.status_code in [200, 503]

        data = response.json()
        # Either closed or error if no price
        assert "status" in data or "error" in data


class TestProfitTargetWithAutoTargets:
    """Tests for updating profit targets on trades that have auto (key level TP) targets.

    Regression tests for the bug where auto targets were preserved unconditionally,
    causing quantity validation to fail when manual targets covered all contracts.
    """

    async def _create_trade_with_auto_targets(
        self, test_data, db_pool, quantity: int = 3, auto_targets: list[dict] | None = None
    ) -> str:
        """Create a trade with pre-existing auto targets in exit_settings."""
        trade_id: str = await test_data.create_trade(quantity=quantity, entry_price=6000.0)

        if auto_targets is None:
            auto_targets = [
                {
                    "points": 25.0,
                    "quantity": quantity,
                    "level": "D21EMA",
                    "origin": "auto",
                    "status": "pending",
                    "level_price": 6025.0,
                }
            ]

        exit_settings = {
            "stop_loss": {"price": 5985.0},
            "take_profit": {"remainder": {"enabled": True, "points": 55.0}},
            "targets": auto_targets,
        }
        await db_pool.execute(
            "UPDATE keryx_trades SET exit_settings = $1 WHERE id = $2::uuid",
            json.dumps(exit_settings),
            trade_id,
        )
        return trade_id

    @pytest.mark.asyncio
    async def test_tiered_targets_replace_auto_when_fully_covering(
        self, client, test_data, db_pool
    ):
        """Manual targets covering all contracts should replace auto targets (not stack)."""
        trade_id = await self._create_trade_with_auto_targets(test_data, db_pool, quantity=3)

        # User sets tiered targets for all 3 contracts (2 + 1)
        response = await client.patch(
            f"trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 20.0, "quantity": 2, "level": "custom"},
                    {"points": 40.0, "quantity": 1, "level": "custom"},
                ]
            },
        )

        assert response.status_code == 200, (
            f"Expected 200 but got {response.status_code}: {response.json()}"
        )

    @pytest.mark.asyncio
    async def test_single_price_target_replaces_auto_when_fully_covering(
        self, client, test_data, db_pool
    ):
        """Single price_profit_target for all contracts should replace auto targets."""
        trade_id = await self._create_trade_with_auto_targets(test_data, db_pool, quantity=3)

        response = await client.patch(
            f"trades/{trade_id}/price-profit-target",
            json={"price_profit_target": 6050.0},
        )

        assert response.status_code == 200, (
            f"Expected 200 but got {response.status_code}: {response.json()}"
        )

    @pytest.mark.asyncio
    async def test_partial_manual_pads_with_placeholder(self, client, test_data, db_pool):
        """Under the bracket invariant, the edit endpoint replaces all slots
        with the merged list (padding placeholders if user supplied <2 real
        targets). It does NOT preserve pre-existing auto targets — the user's
        input is treated as the desired final state. A single user target on a
        2-slot bracket → slot 1 real, slot 2 placeholder."""
        auto_targets = [
            {
                "points": 15.0,
                "quantity": 1,
                "level": "D21EMA",
                "origin": "auto",
                "status": "pending",
                "level_price": 6015.0,
            }
        ]
        trade_id = await self._create_trade_with_auto_targets(
            test_data, db_pool, quantity=3, auto_targets=auto_targets
        )

        response = await client.patch(
            f"trades/{trade_id}/price-profit-target",
            json={"targets": [{"points": 30.0, "quantity": 2, "level": "custom"}]},
        )

        assert response.status_code == 200

        row = await db_pool.fetchval(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1::uuid", trade_id
        )
        stored = json.loads(row) if isinstance(row, str) else row
        stored_targets = stored.get("targets", [])
        real_targets = [t for t in stored_targets if int(t.get("quantity", 0)) > 0]
        assert len(real_targets) == 2
        origins = {t.get("origin") for t in real_targets}
        assert "manual" in origins, "user-supplied target retained as manual"
        assert "placeholder" in origins, "missing slot padded with placeholder"

    @pytest.mark.asyncio
    async def test_filled_auto_targets_not_counted(self, client, test_data, db_pool):
        """Filled auto targets should not block new manual targets."""
        auto_targets = [
            {
                "points": 15.0,
                "quantity": 2,
                "level": "D21EMA",
                "origin": "auto",
                "status": "filled",
                "level_price": 6015.0,
            }
        ]
        trade_id = await self._create_trade_with_auto_targets(
            test_data, db_pool, quantity=3, auto_targets=auto_targets
        )
        # remaining_quantity is 3 (the helper sets it). In reality it would be 1
        # after a partial fill, but we're testing that filled targets don't count.
        # Update remaining_quantity to reflect the partial fill.
        await db_pool.execute(
            "UPDATE keryx_trades SET remaining_quantity = 1 WHERE id = $1::uuid", trade_id
        )

        response = await client.patch(
            f"trades/{trade_id}/price-profit-target",
            json={"targets": [{"points": 30.0, "quantity": 1, "level": "custom"}]},
        )

        assert response.status_code == 200

        row = await db_pool.fetchval(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1::uuid", trade_id
        )
        stored = json.loads(row) if isinstance(row, str) else row
        real_targets = [
            t
            for t in stored.get("targets", [])
            if int(t.get("quantity", 0)) > 0 and t.get("level") != "remainder"
        ]
        # remaining_quantity=1 → a single native bracket → exactly 1 real TP (the
        # user's manual target). A 1-lot can't carve two qty>0 slots, so there is
        # no placeholder pair (the filled auto target is not counted either).
        assert len(real_targets) == 1

        manual = real_targets[0]
        assert manual.get("origin") == "manual"
        assert float(manual["points"]) == 30.0
        assert manual["level"] == "custom"


class TestProfitTargetBracketInvariant:
    """The TP-edit endpoint is modify-only under the bracket invariant.

    A bracket has exactly 2 TP slots; the endpoint never adds, never cancels —
    only modifies prices in place. Submitting more than 2 targets is rejected.
    """

    async def _create_trade_with_two_tps(self, test_data, db_pool, *, quantity: int = 2) -> str:
        trade_id: str = await test_data.create_trade(quantity=quantity, entry_price=6000.0)
        exit_settings = {
            "stop_loss": {"price": 5980.0},
            "targets": [
                {
                    "points": 25.0,
                    "quantity": 1,
                    "level": "tp1",
                    "origin": "auto",
                    "status": "pending",
                    "level_price": 6025.0,
                },
                {
                    "points": 50.0,
                    "quantity": 1,
                    "level": "tp2",
                    "origin": "auto",
                    "status": "pending",
                    "level_price": 6050.0,
                },
            ],
        }
        await db_pool.execute(
            "UPDATE keryx_trades SET exit_settings = $1 WHERE id = $2::uuid",
            json.dumps(exit_settings),
            trade_id,
        )
        return trade_id

    @pytest.mark.asyncio
    async def test_three_targets_rejected(self, client, test_data, db_pool):
        """More than 2 real targets returns 422 — close and re-enter to change structure."""
        trade_id = await self._create_trade_with_two_tps(test_data, db_pool, quantity=3)

        response = await client.patch(
            f"trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 20.0, "quantity": 1, "level": "custom"},
                    {"points": 40.0, "quantity": 1, "level": "custom"},
                    {"points": 60.0, "quantity": 1, "level": "custom"},
                ]
            },
        )

        assert response.status_code == 422
        detail = response.json()["detail"]
        assert "2 TPs" in detail or "close and re-enter" in detail.lower()

    @pytest.mark.asyncio
    async def test_two_targets_modify_in_place(self, client, test_data, db_pool):
        """Submitting 2 targets updates both slots; DB targets reflect new prices."""
        trade_id = await self._create_trade_with_two_tps(test_data, db_pool, quantity=2)

        response = await client.patch(
            f"trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 30.0, "quantity": 1, "level": "edited1"},
                    {"points": 70.0, "quantity": 1, "level": "edited2"},
                ]
            },
        )

        assert response.status_code == 200, response.json()

        row = await db_pool.fetchval(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1::uuid", trade_id
        )
        stored = json.loads(row) if isinstance(row, str) else row
        targets = stored.get("targets", [])
        real_targets = [t for t in targets if int(t.get("quantity", 0)) > 0]
        assert len(real_targets) == 2
        points = sorted(float(t["points"]) for t in real_targets)
        assert points == [30.0, 70.0]

    @pytest.mark.asyncio
    async def test_one_target_pads_slot_two_with_placeholder(self, client, test_data, db_pool):
        """Submitting 1 target → slot 0 = real, slot 1 = placeholder (1500 pts)."""
        trade_id = await self._create_trade_with_two_tps(test_data, db_pool, quantity=2)

        response = await client.patch(
            f"trades/{trade_id}/price-profit-target",
            json={"targets": [{"points": 30.0, "quantity": 1, "level": "real"}]},
        )

        assert response.status_code == 200, response.json()

        row = await db_pool.fetchval(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1::uuid", trade_id
        )
        stored = json.loads(row) if isinstance(row, str) else row
        targets = [t for t in stored.get("targets", []) if int(t.get("quantity", 0)) > 0]
        assert len(targets) == 2

        origins = {t.get("origin") for t in targets}
        assert "placeholder" in origins, (
            "second slot must be a placeholder when user provides 1 real target"
        )

        placeholder = next(t for t in targets if t.get("origin") == "placeholder")
        assert float(placeholder["points"]) == 1500.0

    @pytest.mark.asyncio
    async def test_single_price_target_pads_slot_two_with_placeholder(
        self, client, test_data, db_pool
    ):
        """Single price_profit_target form → slot 0 = real, slot 1 = placeholder."""
        trade_id = await self._create_trade_with_two_tps(test_data, db_pool, quantity=2)

        response = await client.patch(
            f"trades/{trade_id}/price-profit-target",
            json={"price_profit_target": 6080.0},
        )

        assert response.status_code == 200, response.json()

        row = await db_pool.fetchval(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1::uuid", trade_id
        )
        stored = json.loads(row) if isinstance(row, str) else row
        targets = [t for t in stored.get("targets", []) if int(t.get("quantity", 0)) > 0]
        origins = {t.get("origin") for t in targets}
        assert "placeholder" in origins
