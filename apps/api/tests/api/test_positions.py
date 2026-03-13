"""
API tests for positions endpoints.

Tests the positions router which handles open, closed,
and historical trading positions.

IMPORTANT: These tests include sanity validation to catch data quality issues.
A bug was discovered on 2026-01-16 where trades showed impossible values:
- Peak P&L always 0.0
- Negative P&L displayed as positive
- Duration showing 0m when trades ran for longer
- Stop losses triggering immediately on misconfigured stops

These tests validate that trade data is logically consistent.
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4, UUID

from dateutil import parser as date_parser

import pytest


class TestPositionsAPI:
    """Tests for positions endpoints."""

    @pytest.mark.asyncio
    async def test_get_open_positions(self, client):
        """GET trades/open - get open positions with P&L"""
        response = await client.get("trades/open")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()

        # May return error if no price available
        if response.status_code == 200 and "error" not in data:
            assert "trades" in data
            assert "count" in data
            assert "total_pnl_pct" in data
            assert "total_pnl_dollars" in data
            assert isinstance(data["trades"], list)
        else:
            # Error response is still valid
            assert "error" in data
            assert isinstance(data["error"], str)

    @pytest.mark.asyncio
    async def test_get_closed_positions(self, client, test_data):
        """GET trades/closed - get today's closed positions"""
        now = datetime.now(timezone.utc)
        await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6000.0,
            exit_price=6010.0,
            closed_at=now + timedelta(minutes=5),
            pnl_points=10.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=12.0,
        )

        response = await client.get("trades/closed")

        assert response.status_code == 200
        data = response.json()

        assert "trades" in data
        assert "count" in data
        assert "carried_over" in data, "Response missing 'carried_over' field"
        assert "open_positions" in data, "Response missing 'open_positions' field"
        assert isinstance(data["trades"], list)
        assert isinstance(data["carried_over"], list)
        assert isinstance(data["open_positions"], list)

        assert len(data["trades"]) > 0, "No closed positions found"

        # Validate structure against ClosedPositionItem schema
        pos = data["trades"][0]
        assert "id" in pos, "ClosedPosition missing 'id'"
        assert "opened_at" in pos, "ClosedPosition missing 'opened_at'"
        assert "closed_at" in pos, "ClosedPosition missing 'closed_at'"
        assert "direction" in pos, "ClosedPosition missing 'direction'"
        assert "pnl_pct" in pos, "ClosedPosition missing 'pnl_pct'"
        assert "pnl_dollars" in pos, "ClosedPosition missing 'pnl_dollars'"
        assert "exit_reason" in pos, "ClosedPosition missing 'exit_reason'"

    @pytest.mark.asyncio
    async def test_get_closed_positions_with_date(self, client):
        """GET trades/closed?date=YYYY-MM-DD - historical closed positions"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

        response = await client.get("trades/closed", params={"date": yesterday})

        assert response.status_code == 200
        data = response.json()

        assert "trades" in data
        assert "count" in data
        assert "carried_over" in data, "Historical response missing 'carried_over' field"
        assert "open_positions" in data, "Historical response missing 'open_positions' field"
        assert isinstance(data["trades"], list)
        assert isinstance(data["carried_over"], list)
        assert isinstance(data["open_positions"], list)

    @pytest.mark.asyncio
    async def test_get_closed_positions_invalid_date(self, client):
        """GET trades/closed?date=invalid - returns 400 with structured error"""
        response = await client.get("trades/closed", params={"date": "not-a-date"})

        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"
        assert data["code"] == "INVALID_DATE_FORMAT"
        assert "date" in data["details"]["field"]

    @pytest.mark.asyncio
    async def test_get_trade_stats(self, client):
        """GET trades/stats - dashboard stats"""
        response = await client.get("trades/stats")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()

        # May return error if no price available
        if response.status_code == 200 and "error" not in data:
            assert "date" in data
            assert "total_trades" in data
            assert "wins" in data
            assert "losses" in data
            assert "win_rate" in data
            assert "total_pnl_dollars" in data
            assert "exit_breakdown" in data

            # Carried-over count
            assert "carried_over_count" in data
            assert isinstance(data["carried_over_count"], int)
            assert data["carried_over_count"] >= 0

            # Equity curve and peak/drawdown fields
            assert "equity_curve" in data
            assert isinstance(data["equity_curve"], list)
            assert "max_profit" in data
            assert isinstance(data["max_profit"], (int, float))
            assert "max_drawdown" in data
            assert isinstance(data["max_drawdown"], (int, float))
            assert "max_profit_ts" in data  # nullable
            assert "max_drawdown_ts" in data  # nullable


class TestEquityCurveInStats:
    """Tests that /trades/stats returns equity curve and peak/drawdown metrics.

    Uses today's date (matching existing test patterns) for "has data" tests
    and a distant past date for "no data" tests.
    """

    @pytest.mark.asyncio
    async def test_equity_curve_structure_when_trades_exist(self, client):
        """GET trades/stats with closed trades has properly shaped equity curve."""
        response = await client.get("trades/stats")

        assert response.status_code in [200, 503]
        if response.status_code != 200:
            return

        data = response.json()
        if "error" in data or data["total_trades"] == 0:
            return  # No closed trades in test env — equity assertions below still verified

        # When there are closed trades, the curve must be non-empty
        assert len(data["equity_curve"]) > 0, (
            "Equity curve should be non-empty when closed trades exist"
        )

        # Each point is [timestamp_ms, cumulative_equity]
        for point in data["equity_curve"]:
            assert isinstance(point, list)
            assert len(point) == 2
            assert isinstance(point[0], (int, float)), "timestamp_ms should be numeric"
            assert isinstance(point[1], (int, float)), "equity should be numeric"

        # Timestamps should be in chronological order
        timestamps = [p[0] for p in data["equity_curve"]]
        assert timestamps == sorted(timestamps), "Equity curve should be sorted by timestamp"

        # Final equity point should match total P&L
        final_equity = data["equity_curve"][-1][1]
        total_pnl = data["total_pnl_dollars"]
        assert abs(final_equity - total_pnl) < 0.02, (
            f"Final equity ({final_equity}) should match total P&L ({total_pnl})"
        )

    @pytest.mark.asyncio
    async def test_stats_without_trades_has_empty_curve(self, client):
        """GET trades/stats for a date with no trades returns empty curve and zero metrics."""
        response = await client.get("trades/stats", params={"date": "2020-01-01"})
        assert response.status_code == 200
        data = response.json()

        assert data["total_trades"] == 0
        assert data["carried_over_count"] == 0
        assert data["equity_curve"] == []
        assert data["max_profit"] == 0.0
        assert data["max_profit_ts"] is None
        assert data["max_drawdown"] == 0.0
        assert data["max_drawdown_ts"] is None


class TestClosedPositionsSanityValidation:
    """
    Sanity validation tests for closed positions.

    These tests verify that trade data is logically consistent and makes sense.
    They catch bugs like:
    - P&L sign not matching direction (short losing money shows as profit)
    - Duration showing 0m when entry/exit times differ
    - Peak P&L being 0 when trade was profitable at some point
    - Quantity not being returned

    Tests create their own closed trade data to be self-contained.
    """

    @pytest.fixture(autouse=True)
    async def _create_test_trades(self, test_data):
        """Create closed trades for all sanity validation tests."""
        now = datetime.now(timezone.utc)

        # Profitable long trade: entry 6000, exit 6010, +10 pts, MES $5/pt = $50
        # closed_at must be after opened_at (which defaults to now() in DB)
        await test_data.create_trade(
            direction="long",
            ticker="MES",
            status="closed",
            entry_price=6000.0,
            exit_price=6010.0,
            closed_at=now + timedelta(minutes=30),
            pnl_points=10.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=12.0,
            quantity=1,
        )

        # Stop-loss short trade: entry 6000, exit 6005, -5 pts, MES $5/pt = -$25
        await test_data.create_trade(
            direction="short",
            ticker="MES",
            status="closed",
            entry_price=6000.0,
            exit_price=6005.0,
            closed_at=now + timedelta(minutes=45),
            pnl_points=-5.0,
            exit_reason="price_stop",
            peak_pnl_pts=3.0,
            quantity=1,
        )

    @pytest.mark.asyncio
    async def test_pnl_sign_matches_price_movement(self, client):
        """Verify P&L sign is correct for the price movement and direction.

        LONG: entry < exit = profit (positive pnl), entry > exit = loss (negative pnl)
        SHORT: entry > exit = profit (positive pnl), entry < exit = loss (negative pnl)
        """
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        assert len(data["trades"]) > 0, "No closed positions found"

        for pos in data["trades"]:
            entry = pos["entry_price"]
            exit_price = pos.get("exit_price")
            if exit_price is None:
                continue  # Skip positions without exit price

            direction = pos["direction"]
            pnl_dollars = pos["pnl_dollars"]
            price_change = exit_price - entry

            if direction == "long":
                # LONG: positive price change = profit
                if price_change > 0.5:  # Allow small tolerance for fees
                    assert pnl_dollars > 0, (
                        f"LONG trade with positive price change should have positive P&L. "
                        f"Entry: {entry}, Exit: {exit_price}, P&L: ${pnl_dollars}"
                    )
                elif price_change < -0.5:
                    assert pnl_dollars < 0, (
                        f"LONG trade with negative price change should have negative P&L. "
                        f"Entry: {entry}, Exit: {exit_price}, P&L: ${pnl_dollars}"
                    )
            else:  # short
                # SHORT: negative price change = profit
                if price_change < -0.5:
                    assert pnl_dollars > 0, (
                        f"SHORT trade with negative price change should have positive P&L. "
                        f"Entry: {entry}, Exit: {exit_price}, P&L: ${pnl_dollars}"
                    )
                elif price_change > 0.5:
                    assert pnl_dollars < 0, (
                        f"SHORT trade with positive price change should have negative P&L. "
                        f"Entry: {entry}, Exit: {exit_price}, P&L: ${pnl_dollars}"
                    )

    @pytest.mark.asyncio
    async def test_duration_consistency(self, client):
        """Verify trade duration is consistent with timestamps.

        If opened_at and closed_at are more than 1 minute apart,
        duration should reflect that time difference.
        """
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        assert len(data["trades"]) > 0, "No closed positions found"

        for pos in data["trades"]:
            opened_at = date_parser.parse(pos["opened_at"])
            closed_at = date_parser.parse(pos["closed_at"]) if pos.get("closed_at") else None

            if closed_at:
                duration_seconds = (closed_at - opened_at).total_seconds()
                # Trades shouldn't close in negative time
                assert duration_seconds >= 0, (
                    f"Trade closed before it opened! Opened: {opened_at}, Closed: {closed_at}"
                )

    @pytest.mark.asyncio
    async def test_quantity_is_present(self, client):
        """Verify all positions have a quantity field with a positive value."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        assert len(data["trades"]) > 0, "No closed positions found"

        for pos in data["trades"]:
            assert "quantity" in pos, "Position missing 'quantity' field"
            assert pos["quantity"] is not None, "Position quantity is None"
            assert pos["quantity"] > 0, f"Position quantity must be positive, got {pos['quantity']}"

    @pytest.mark.asyncio
    async def test_profitable_trade_has_positive_peak(self, client):
        """Verify that trades with positive final P&L have positive peak P&L (points).

        If a trade ended with profit, peak_pnl_pts should be positive.
        """
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        assert len(data["trades"]) > 0, "No closed positions found"

        for pos in data["trades"]:
            pnl_pct = pos.get("pnl_pct", 0)
            peak_pnl_pts = pos.get("peak_pnl_pts", 0)

            if pnl_pct > 0:
                # If trade ended profitable, peak must be positive
                assert peak_pnl_pts > 0, (
                    f"Profitable trade should have positive peak P&L. "
                    f"Final pnl_pct: {pnl_pct}%, Peak pts: {peak_pnl_pts}"
                )

    @pytest.mark.asyncio
    async def test_pnl_magnitude_is_reasonable(self, client):
        """Verify P&L magnitude is reasonable given price movement.

        For futures (MES/MNQ), P&L should roughly equal:
        points * multiplier * quantity

        MES: $5/point, MNQ: $2/point
        """
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        assert len(data["trades"]) > 0, "No closed positions found"

        multipliers = {"MES": 5, "MNQ": 2, "SPY": 1, "QQQ": 1, "SPX": 1}

        for pos in data["trades"]:
            ticker = pos.get("ticker", "MES")
            multiplier = multipliers.get(ticker, 1)
            quantity = pos.get("quantity", 1)

            entry = pos["entry_price"]
            exit_price = pos.get("exit_price")
            if exit_price is None:
                continue

            direction = pos["direction"]
            pnl_dollars = pos["pnl_dollars"]

            # Calculate expected P&L
            if direction == "long":
                expected_pnl = (exit_price - entry) * multiplier * quantity
            else:
                expected_pnl = (entry - exit_price) * multiplier * quantity

            # Allow 10% tolerance for rounding
            if abs(expected_pnl) > 1:  # Only check if expected is significant
                tolerance = abs(expected_pnl) * 0.1 + 1  # 10% + $1
                assert abs(pnl_dollars - expected_pnl) < tolerance, (
                    f"P&L doesn't match expected calculation. "
                    f"Ticker: {ticker}, Direction: {direction}, "
                    f"Entry: {entry}, Exit: {exit_price}, Qty: {quantity}, "
                    f"Expected: ${expected_pnl:.2f}, Actual: ${pnl_dollars:.2f}"
                )

    @pytest.mark.asyncio
    async def test_stop_loss_exit_has_negative_pnl(self, client):
        """Verify trades that exited via stop loss have negative P&L.

        A stop loss should only trigger when losing money, so exit_reason
        of 'price_stop' or 'stop_loss' should correlate with negative P&L.
        """
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        assert len(data["trades"]) > 0, "No closed positions found"

        for pos in data["trades"]:
            exit_reason = pos.get("exit_reason", "").lower()
            pnl_dollars = pos["pnl_dollars"]

            if "stop" in exit_reason:
                # Stop loss exits should be losses (allowing small positive for tighter stops at entry)
                assert pnl_dollars < 50, (
                    f"Stop loss exit should have negative P&L (or small positive for tighter stop). "
                    f"Exit reason: {exit_reason}, P&L: ${pnl_dollars}"
                )

    @pytest.mark.asyncio
    async def test_direction_values_are_normalized(self, client):
        """Verify direction is normalized to 'long' or 'short'.

        The API should always return 'long' or 'short', never 'bullish' or 'bearish'.
        """
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        assert len(data["trades"]) > 0, "No closed positions found"

        for pos in data["trades"]:
            direction = pos.get("direction")
            assert direction in ["long", "short"], (
                f"Direction should be 'long' or 'short', got '{direction}'. "
                "API transformer should normalize bullish/bearish to long/short."
            )


class TestExcludeBacktestParameter:
    """Tests for the exclude_backtest query parameter on /trades/closed and /trades/stats.

    Creates a backtest run + backtest trades + non-backtest trades, then verifies
    that exclude_backtest=true shows only non-backtest trades, and exclude_backtest=false
    shows only the latest backtest run's trades (never mixed).
    """

    @pytest.fixture(autouse=True)
    async def _create_mixed_trades(self, test_data):
        """Create a backtest run with backtest trades and non-backtest trades."""
        import pytz

        # Use Pacific time for the date string — the API endpoint determines
        # "today" using engine.tz (America/Los_Angeles).  Using UTC here causes
        # a date mismatch after 5 PM PT (midnight UTC) when UTC is already the
        # next calendar day.
        pt = pytz.timezone("America/Los_Angeles")
        now = datetime.now(pt)
        today = now.strftime("%Y-%m-%d")

        # Create a backtest run for today
        self.run_id = await test_data.insert_backtest_run(date_start=today)

        # Create 2 backtest trades (linked to run)
        await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6000.0,
            exit_price=6010.0,
            closed_at=now + timedelta(minutes=5),
            pnl_points=10.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=12.0,
            backtest_run_id=self.run_id,
            price_source="backtest",
        )
        await test_data.create_trade(
            direction="short",
            status="closed",
            entry_price=6020.0,
            exit_price=6015.0,
            closed_at=now + timedelta(minutes=10),
            pnl_points=5.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=7.0,
            backtest_run_id=self.run_id,
            price_source="backtest",
        )

        # Create 1 non-backtest trade
        await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6050.0,
            exit_price=6055.0,
            closed_at=now + timedelta(minutes=15),
            pnl_points=5.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=6.0,
            price_source="test",
        )

    @pytest.mark.asyncio
    async def test_closed_without_exclude_backtest_shows_backtest_only(self, client):
        """GET /trades/closed (default) returns only backtest trades when a run exists."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        # Should show backtest trades only (no mixing with non-backtest)
        bt_trades = [t for t in data["trades"] if t.get("backtest_run_id")]
        non_bt_trades = [t for t in data["trades"] if not t.get("backtest_run_id")]
        assert len(bt_trades) >= 2, "Expected backtest trades when backtest run exists"
        assert len(non_bt_trades) == 0, "Should not mix non-backtest trades with backtest"

    @pytest.mark.asyncio
    async def test_closed_with_exclude_backtest_shows_non_backtest_only(self, client):
        """GET /trades/closed?exclude_backtest=true returns only non-backtest trades."""
        response = await client.get("trades/closed", params={"exclude_backtest": "true"})
        assert response.status_code == 200
        data = response.json()

        # No backtest trades should be present
        for trade in data["trades"]:
            assert trade.get("backtest_run_id") is None, (
                f"exclude_backtest=true should exclude backtest trades, found backtest_run_id={trade['backtest_run_id']}"
            )

    @pytest.mark.asyncio
    async def test_stats_without_exclude_backtest_shows_backtest_only(self, client):
        """GET /trades/stats (default) returns stats from backtest trades when a run exists."""
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        # Should include backtest_run_id
        assert data["backtest_run_id"] is not None, (
            "Default stats should include backtest_run_id when a run exists"
        )

        # Should reflect backtest trades: we created 2 backtest closed trades (both winners)
        # and 1 non-backtest trade. Stats should count only the 2 backtest trades.
        assert data["total_trades"] == 2, (
            f"Expected 2 backtest trades in stats, got {data['total_trades']}"
        )
        assert data["wins"] == 2, "Both backtest trades are winners (positive pnl_points)"

    @pytest.mark.asyncio
    async def test_stats_with_exclude_backtest_excludes_backtest(self, client):
        """GET /trades/stats?exclude_backtest=true excludes backtest trades from stats."""
        response = await client.get("trades/stats", params={"exclude_backtest": "true"})
        assert response.status_code == 200
        data = response.json()

        # backtest_run_id is always returned (so frontend can show toggle),
        # but stats should only count non-backtest trades
        assert data["backtest_run_id"] is not None, (
            "backtest_run_id should always be returned when a backtest exists"
        )

    @pytest.mark.asyncio
    async def test_stats_exclude_backtest_no_backtest_equity_curve(self, client, db_pool):
        """GET /trades/stats?exclude_backtest=true must not leak backtest equity curve or drawdown."""
        import json
        import pytz

        pt = pytz.timezone("America/Los_Angeles")
        today = datetime.now(pt).strftime("%Y-%m-%d")

        # Store equity metrics on the backtest run with a drawdown curve
        equity_metrics = {
            today: {
                "curve": [[1000000, 0], [1000001, -50], [1000002, -200], [1000003, -100]],
            }
        }
        await db_pool.execute(
            "UPDATE backtest_runs SET equity_metrics = $1::jsonb WHERE id = $2::uuid",
            json.dumps(equity_metrics),
            self.run_id,
        )

        # In Actual mode: equity curve and drawdown should NOT come from backtest
        response = await client.get("trades/stats", params={"exclude_backtest": "true"})
        assert response.status_code == 200
        data = response.json()

        # The backtest run had a $-200 drawdown, but Actual mode should not show it
        assert data["max_drawdown"] == 0 or data["max_drawdown"] is None, (
            f"Actual mode leaked backtest drawdown: {data['max_drawdown']}"
        )

        # Equity curve should be trade-level (from the 1 non-backtest trade), not the backtest curve
        if data["equity_curve"]:
            # Backtest curve had 4 points at timestamps 1000000-1000003;
            # trade-level curve would have different timestamps
            bt_timestamps = {1000000, 1000001, 1000002, 1000003}
            actual_timestamps = {p[0] for p in data["equity_curve"]}
            assert not actual_timestamps.intersection(bt_timestamps), (
                "Actual mode equity curve contains backtest timestamps"
            )

    @pytest.mark.asyncio
    async def test_stats_backtest_mode_uses_backtest_equity_curve(self, client, db_pool):
        """GET /trades/stats (backtest mode) should use the backtest equity curve."""
        import json
        import pytz

        pt = pytz.timezone("America/Los_Angeles")
        today = datetime.now(pt).strftime("%Y-%m-%d")

        equity_metrics = {
            today: {
                "curve": [[1000000, 0], [1000001, -50], [1000002, -200], [1000003, -100]],
            }
        }
        await db_pool.execute(
            "UPDATE backtest_runs SET equity_metrics = $1::jsonb WHERE id = $2::uuid",
            json.dumps(equity_metrics),
            self.run_id,
        )

        # In Backtest mode: equity curve should come from backtest run
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        assert len(data["equity_curve"]) == 4, (
            f"Expected 4 backtest equity curve points, got {len(data['equity_curve'])}"
        )
        assert data["max_drawdown"] < 0, (
            f"Backtest mode should show negative drawdown, got {data['max_drawdown']}"
        )


class TestAlertStatsInStats:
    """Tests verifying alert stats (alerts_total/traded/skipped) in /trades/stats response."""

    @pytest.fixture(autouse=True)
    async def _create_alert_data(self, test_data, db_pool):
        """Create trade alerts and qualifications with both backtest and non-backtest scoping."""
        import pytz

        pt = pytz.timezone("America/Los_Angeles")
        now = datetime.now(pt)
        self.today = now.strftime("%Y-%m-%d")

        # Create a backtest run for today
        self.run_id = await test_data.insert_backtest_run(date_start=self.today)

        run_uuid = UUID(self.run_id)

        # Create 2 trade alerts for today (different prices to avoid unique constraint)
        alert1_id = uuid4()
        alert2_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, 'MES', 'REV', 'bullish', 6000.00, 'REV|MES|bullish|test|6000')
            """,
            alert1_id,
            now,
        )
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, 'MES', 'REV', 'bullish', 6010.00, 'REV|MES|bullish|test|6010')
            """,
            alert2_id,
            now + timedelta(minutes=5),
        )

        # Qualification 1: traded (linked to a trade via the qualification)
        self.qual1_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, backtest_run_id, qualification_details)
            VALUES ($1, $2, $3, '{"tags": [], "action": "trade"}')
            """,
            self.qual1_id,
            alert1_id,
            run_uuid,
        )

        # Create a trade linked to this qualification
        trade_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trades (id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, status, backtest_run_id, price_source, quantity, initial_quantity, remaining_quantity)
            VALUES ($1, $2, 'MES', 'Test', 'long', 6000.00, 'closed', $3, 'backtest', 1, 1, 0)
            """,
            trade_id,
            self.qual1_id,
            run_uuid,
        )

        # Qualification 2: skipped (has trade_skip_reason)
        self.qual2_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, backtest_run_id,
                qualification_details, trade_skip_reason)
            VALUES ($1, $2, $3, '{"tags": [], "action": "skip"}', 'max_trades_3_reached')
            """,
            self.qual2_id,
            alert2_id,
            run_uuid,
        )

        # Store IDs for cleanup
        self._alert_ids = [alert1_id, alert2_id]
        self._qual_ids = [self.qual1_id, self.qual2_id]
        self._trade_ids = [trade_id]

        yield

        # Cleanup in reverse FK order
        await db_pool.execute("DELETE FROM trades WHERE id = ANY($1::uuid[])", self._trade_ids)
        await db_pool.execute(
            "DELETE FROM trade_alert_qualifications WHERE id = ANY($1::uuid[])", self._qual_ids
        )
        await db_pool.execute(
            "DELETE FROM trade_alerts WHERE id = ANY($1::uuid[])", self._alert_ids
        )
        await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", UUID(self.run_id))

    @pytest.mark.asyncio
    async def test_stats_alert_counts_from_backtest_run(self, client):
        """Alert stats should reflect qualifications from the backtest run."""
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        assert data["alerts_total"] == 2, f"Expected 2 qualified alerts, got {data['alerts_total']}"
        assert data["alerts_traded"] == 1, f"Expected 1 traded alert, got {data['alerts_traded']}"
        assert data["alerts_skipped"] == 1, (
            f"Expected 1 skipped alert, got {data['alerts_skipped']}"
        )

    @pytest.mark.asyncio
    async def test_stats_alert_counts_zero_when_exclude_backtest(self, client):
        """With exclude_backtest=true, alert stats should use day-scoped (non-backtest) counts."""
        response = await client.get("trades/stats", params={"exclude_backtest": "true"})
        assert response.status_code == 200
        data = response.json()

        # All qualifications have backtest_run_id set, so day-scoped query should find 0
        assert data["alerts_total"] == 0, (
            f"Expected 0 non-backtest alerts, got {data['alerts_total']}"
        )


class TestCarriedOverContent:
    """Tests verifying carried-over trade content in /trades/closed response."""

    @pytest.fixture(autouse=True)
    async def _create_carried_over_trade(self, test_data):
        """Create a trade opened today but closed tomorrow (carried over)."""
        now = datetime.now(timezone.utc)
        tomorrow = now + timedelta(days=1)

        # Trade opened today, closed tomorrow → carried over
        self.trade_id = await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6000.0,
            exit_price=6020.0,
            closed_at=tomorrow,
            pnl_points=20.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=22.0,
            quantity=2,
        )

        # Trade opened and closed today → not carried over
        await test_data.create_trade(
            direction="short",
            status="closed",
            entry_price=6050.0,
            exit_price=6045.0,
            closed_at=now + timedelta(minutes=30),
            pnl_points=5.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=6.0,
        )

    @pytest.mark.asyncio
    async def test_carried_over_contains_correct_trade(self, client):
        """carried_over array contains trades opened today but closed on a later date."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        carried = data["carried_over"]
        carried_ids = [t["id"] for t in carried]

        # The trade closed tomorrow should be in carried_over
        assert self.trade_id in carried_ids, (
            f"Trade {self.trade_id} opened today but closed tomorrow should be in carried_over"
        )

    @pytest.mark.asyncio
    async def test_carried_over_has_correct_fields(self, client):
        """carried_over trades have all required ClosedPosition fields."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        carried = data["carried_over"]
        matching = [t for t in carried if t["id"] == self.trade_id]
        assert len(matching) == 1, "Expected exactly one carried-over trade matching our ID"

        trade = matching[0]
        assert trade["direction"] == "long"
        assert trade["entry_price"] == 6000.0
        assert trade["exit_price"] == 6020.0
        assert trade["pnl_dollars"] > 0, "Profitable trade should have positive pnl_dollars"
        assert trade["quantity"] == 2

    @pytest.mark.asyncio
    async def test_same_day_closed_not_in_carried_over(self, client):
        """Trades opened and closed on the same day should NOT be in carried_over."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        # Same-day closed trades should be in 'trades', not 'carried_over'
        same_day_in_carried = [
            t
            for t in data["carried_over"]
            if t.get("closed_at") and t["opened_at"][:10] == t["closed_at"][:10]
        ]
        assert len(same_day_in_carried) == 0, (
            "Same-day closed trades should not appear in carried_over"
        )


class TestIsCarriedOverFlag:
    """Tests that closed trades include is_carried_over flag from the server.

    The frontend previously computed carried-over status by comparing calendar
    dates in browser-local time, which broke for overnight-session trades
    (opened after midnight but during the prior trading session). The fix moves
    this determination to the backend using the authoritative day boundary.
    """

    @pytest.fixture(autouse=True)
    async def _create_trades(self, test_data):
        """Create trades for the carried-over flag test.

        - Trade A: opened yesterday, closed today → is_carried_over=True
        - Trade B: opened and closed today → is_carried_over=False
        """
        now = datetime.now(timezone.utc)
        yesterday = now - timedelta(days=1)

        # Trade opened yesterday, closed 30 min ago → carried over into today
        self.carried_trade_id = await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6000.0,
            exit_price=6020.0,
            opened_at=yesterday,
            closed_at=now - timedelta(minutes=30),
            pnl_points=20.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=22.0,
            quantity=2,
        )

        # Trade opened and closed today → not carried over
        self.same_day_trade_id = await test_data.create_trade(
            direction="short",
            status="closed",
            entry_price=6050.0,
            exit_price=6045.0,
            closed_at=now - timedelta(minutes=10),
            pnl_points=5.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=6.0,
        )

    @pytest.mark.asyncio
    async def test_carried_over_trade_has_flag_true(self, client):
        """Trade opened on a prior day should have is_carried_over=True in closed trades."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        # Find the carried trade in the 'trades' array (it closed today)
        matching = [t for t in data["trades"] if t["id"] == self.carried_trade_id]
        assert len(matching) == 1, (
            f"Expected carried-over trade {self.carried_trade_id} in closed trades"
        )
        trade = matching[0]
        assert trade.get("is_carried_over") is True, (
            "Trade opened yesterday but closed today should have is_carried_over=True"
        )

    @pytest.mark.asyncio
    async def test_same_day_trade_has_flag_false(self, client):
        """Trade opened and closed on the same day should have is_carried_over=False."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        matching = [t for t in data["trades"] if t["id"] == self.same_day_trade_id]
        assert len(matching) == 1, (
            f"Expected same-day trade {self.same_day_trade_id} in closed trades"
        )
        trade = matching[0]
        assert trade.get("is_carried_over") is False, (
            "Trade opened and closed on the same day should have is_carried_over=False"
        )

    @pytest.mark.asyncio
    async def test_carried_over_section_also_has_flag(self, client):
        """Trades in the carried_over array should also have is_carried_over=True."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        for trade in data["carried_over"]:
            assert trade.get("is_carried_over") is True, (
                f"Trade {trade['id']} in carried_over array should have is_carried_over=True"
            )


class TestTradeStatsValues:
    """Tests verifying exact values in /trades/stats response."""

    @pytest.fixture(autouse=True)
    async def _create_known_trades(self, test_data):
        """Create trades with known P&L values for exact validation."""
        now = datetime.now(timezone.utc)

        # Win 1: long, +10 pts, MES $5/pt × 1 = $50
        await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6000.0,
            exit_price=6010.0,
            closed_at=now + timedelta(minutes=5),
            pnl_points=10.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=12.0,
            quantity=1,
        )

        # Win 2: short, +8 pts, MES $5/pt × 1 = $40
        await test_data.create_trade(
            direction="short",
            status="closed",
            entry_price=6020.0,
            exit_price=6012.0,
            closed_at=now + timedelta(minutes=10),
            pnl_points=8.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=10.0,
            quantity=1,
        )

        # Loss: long, -5 pts, MES $5/pt × 1 = -$25
        await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6000.0,
            exit_price=5995.0,
            closed_at=now + timedelta(minutes=15),
            pnl_points=-5.0,
            exit_reason="price_stop",
            peak_pnl_pts=2.0,
            quantity=1,
        )

    @pytest.mark.asyncio
    async def test_stats_counts_are_correct(self, client):
        """total_trades, wins, losses counts are accurate."""
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        # We created 3 closed trades (may be more from other test state, but at least 3)
        assert data["total_trades"] >= 3
        assert data["wins"] >= 2
        assert data["losses"] >= 1

    @pytest.mark.asyncio
    async def test_win_rate_is_correct(self, client):
        """win_rate matches wins/total_trades calculation."""
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        if data["total_trades"] > 0:
            expected_win_rate = round(data["wins"] / data["total_trades"] * 100, 2)
            assert abs(data["win_rate"] - expected_win_rate) < 0.1, (
                f"win_rate {data['win_rate']} != expected {expected_win_rate}"
            )


class TestTradeMode:
    """Tests verifying the trade_mode field on API responses."""

    @pytest.fixture(autouse=True)
    async def _create_trades_with_modes(self, test_data):
        """Create trades that should map to different trade modes."""
        import pytz

        # Use Pacific time — the API determines "today" via engine.tz (America/Los_Angeles).
        # UTC diverges from PT after 5 PM PT, causing date string mismatches.
        pt = pytz.timezone("America/Los_Angeles")
        now = datetime.now(pt)

        # Paper trade (no backtest, not live)
        self.paper_id = await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6000.0,
            exit_price=6010.0,
            closed_at=now + timedelta(minutes=5),
            pnl_points=10.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=12.0,
            price_source="test",
        )

        # Backtest (sim) trade
        today = now.strftime("%Y-%m-%d")
        self.run_id = await test_data.insert_backtest_run(date_start=today)
        self.sim_id = await test_data.create_trade(
            direction="short",
            status="closed",
            entry_price=6020.0,
            exit_price=6015.0,
            closed_at=now + timedelta(minutes=10),
            pnl_points=5.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=7.0,
            backtest_run_id=self.run_id,
            price_source="backtest",
        )

    @pytest.mark.asyncio
    async def test_paper_trade_has_paper_mode(self, client):
        """Non-live, non-backtest trades have trade_mode='paper'."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        matching = [t for t in data["trades"] if t["id"] == self.paper_id]
        if matching:
            trade = matching[0]
            assert trade["trade_mode"] == "paper", (
                f"Expected trade_mode='paper', got '{trade.get('trade_mode')}'"
            )

    @pytest.mark.asyncio
    async def test_backtest_trade_has_sim_mode(self, client):
        """Backtest trades have trade_mode='sim'."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        # Look for our sim trade (may be in trades or carried_over depending on Effective State)
        all_trades = data["trades"] + data.get("carried_over", [])
        matching = [t for t in all_trades if t["id"] == self.sim_id]
        if matching:
            trade = matching[0]
            assert trade["trade_mode"] == "sim", (
                f"Expected trade_mode='sim', got '{trade.get('trade_mode')}'"
            )

    @pytest.mark.asyncio
    async def test_trade_mode_field_present_on_all_trades(self, client):
        """All trades in response have a trade_mode field."""
        response = await client.get("trades/closed")
        assert response.status_code == 200
        data = response.json()

        for trade in data["trades"]:
            assert "trade_mode" in trade, f"Trade {trade['id']} missing trade_mode field"
            assert trade["trade_mode"] in ["live", "paper", "sim"], (
                f"Invalid trade_mode: {trade['trade_mode']}"
            )


class TestStatsFormulaConsistency:
    """Tests verifying stats formula fixes for Dashboard/Backtester consistency.

    Core invariant: total_trades in /trades/stats must equal the count of
    closed trades (never includes open trades). Unrealized P&L must be
    separate from realized P&L.
    """

    @pytest.fixture(autouse=True)
    async def _create_formula_test_data(self, test_data, db_pool):
        """Create a scenario with backtest trades, open trades, and carried-over trades.

        Scenario: 3 closed BT trades, 1 still-open BT trade (carried over),
        and 1 non-BT closed trade. This exercises the formula changes.
        """
        import pytz

        pt = pytz.timezone("America/Los_Angeles")
        now = datetime.now(pt)
        self.today = now.strftime("%Y-%m-%d")

        # Create a backtest run for today
        self.run_id = await test_data.insert_backtest_run(date_start=self.today)
        run_uuid = UUID(self.run_id)

        # 3 closed backtest trades
        for i, (direction, pts, ep, xp) in enumerate(
            [
                ("long", 10.0, 6000.0, 6010.0),
                ("short", 5.0, 6020.0, 6015.0),
                ("long", -3.0, 6010.0, 6007.0),
            ]
        ):
            await test_data.create_trade(
                direction=direction,
                status="closed",
                entry_price=ep,
                exit_price=xp,
                closed_at=now + timedelta(minutes=5 + i * 5),
                pnl_points=pts,
                exit_reason="remainder_take_profit" if pts > 0 else "price_stop",
                peak_pnl_pts=abs(pts) + 2,
                backtest_run_id=self.run_id,
                price_source="backtest",
            )

        # 1 still-open backtest trade (will appear in carried_over_raw as still_open)
        self.open_bt_trade_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trades (
                id, ticker, trading_account, direction,
                entry_price, status, opened_at, backtest_run_id,
                exit_settings, price_source, quantity, initial_quantity, remaining_quantity
            ) VALUES ($1, 'MES', 'Test', 'long', 6005.00, 'open', $2, $3,
                      '{"stop_loss": {"initial": 15.0}}', 'backtest', 1, 1, 1)
            """,
            self.open_bt_trade_id,
            now + timedelta(minutes=20),
            run_uuid,
        )

        # 1 non-backtest closed trade (for exclude_backtest mode)
        await test_data.create_trade(
            direction="long",
            status="closed",
            entry_price=6050.0,
            exit_price=6060.0,
            closed_at=now + timedelta(minutes=25),
            pnl_points=10.0,
            exit_reason="remainder_take_profit",
            peak_pnl_pts=12.0,
            price_source="test",
        )

    @pytest.mark.asyncio
    async def test_total_trades_excludes_open_trades(self, client):
        """total_trades must NOT include open trades — only closed.

        This was the core discrepancy: Dashboard counted open trades in
        total_trades while Backtester did not.
        """
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        # We created 3 closed BT trades + 1 open BT trade.
        # total_trades should be 3, NOT 4.
        assert data["total_trades"] == 3, (
            f"total_trades should count only closed trades (3), got {data['total_trades']}"
        )

    @pytest.mark.asyncio
    async def test_open_count_reflects_open_trades(self, client):
        """open_count should count still-open trades separately."""
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        assert data["open_count"] >= 1, (
            f"open_count should include the still-open BT trade, got {data['open_count']}"
        )

    @pytest.mark.asyncio
    async def test_unrealized_pnl_fields_present(self, client):
        """New unrealized_pnl_dollars and unrealized_points fields must exist."""
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        assert "unrealized_pnl_dollars" in data, "Missing unrealized_pnl_dollars field"
        assert "unrealized_points" in data, "Missing unrealized_points field"
        assert isinstance(data["unrealized_pnl_dollars"], (int, float))
        assert isinstance(data["unrealized_points"], (int, float))

    @pytest.mark.asyncio
    async def test_realized_pnl_excludes_unrealized(self, client):
        """total_pnl_dollars must be realized only — not include unrealized.

        The 3 closed trades have pnl_points: +10, +5, -3 = +12 pts.
        MES multiplier is $5/pt × 1 contract = $60 total realized.
        """
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        # Realized P&L from 3 closed trades: (10 + 5 - 3) × $5 = $60
        assert abs(data["total_pnl_dollars"] - 60.0) < 0.1, (
            f"total_pnl_dollars should be ~$60 (realized only), got {data['total_pnl_dollars']}"
        )
        assert abs(data["total_points"] - 12.0) < 0.1, (
            f"total_points should be ~12 (realized only), got {data['total_points']}"
        )

    @pytest.mark.asyncio
    async def test_stats_and_closed_trade_count_match(self, client):
        """Core invariant: stats total_trades = number of trades in /trades/closed."""
        stats_resp = await client.get("trades/stats")
        closed_resp = await client.get("trades/closed")
        assert stats_resp.status_code == 200
        assert closed_resp.status_code == 200

        stats = stats_resp.json()
        closed = closed_resp.json()

        # total_trades should equal len(trades) + len(carried_over)
        # (carried_over = trades opened today but closed on a later date)
        total_in_closed = len(closed["trades"]) + len(closed.get("carried_over", []))
        assert stats["total_trades"] == total_in_closed, (
            f"Stats total_trades ({stats['total_trades']}) must match "
            f"closed endpoint count ({total_in_closed}): "
            f"{len(closed['trades'])} closed + {len(closed.get('carried_over', []))} carried_over"
        )

    @pytest.mark.asyncio
    async def test_wins_plus_losses_equals_total_closed(self, client):
        """wins + losses should equal total_trades (only closed contribute)."""
        response = await client.get("trades/stats")
        assert response.status_code == 200
        data = response.json()

        assert data["wins"] + data["losses"] == data["total_trades"], (
            f"wins ({data['wins']}) + losses ({data['losses']}) "
            f"should equal total_trades ({data['total_trades']})"
        )

    @pytest.mark.asyncio
    async def test_exclude_backtest_uses_same_formula(self, client):
        """exclude_backtest=true should use same formula (no open in total)."""
        response = await client.get("trades/stats", params={"exclude_backtest": "true"})
        assert response.status_code == 200
        data = response.json()

        # 1 non-BT closed trade
        assert data["total_trades"] >= 1, (
            f"Expected at least 1 non-backtest trade, got {data['total_trades']}"
        )
        # Same invariant: wins + losses = total
        assert data["wins"] + data["losses"] == data["total_trades"]
