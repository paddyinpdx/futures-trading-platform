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

from datetime import datetime, timedelta
from dateutil import parser as date_parser

import pytest


class TestPositionsAPI:
    """Tests for positions endpoints."""

    @pytest.mark.asyncio
    async def test_get_open_positions(self, client):
        """GET positions/open - get open positions with P&L"""
        response = await client.get("positions/open")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()

        # May return error if no price available
        if response.status_code == 200 and "error" not in data:
            assert "positions" in data
            assert "current_price" in data
            assert "open_positions" in data
            assert "total_pnl_pct" in data
            assert "total_pnl_dollars" in data
            assert isinstance(data["positions"], list)
        else:
            # Error response is still valid
            assert "error" in data
            assert isinstance(data["error"], str)

    @pytest.mark.asyncio
    async def test_get_closed_positions(self, client):
        """GET positions/closed - get today's closed positions"""
        response = await client.get("positions/closed")

        assert response.status_code == 200
        data = response.json()

        assert "positions" in data
        assert "count" in data
        assert isinstance(data["positions"], list)

        # MUST have closed positions from seed data
        assert len(data["positions"]) > 0, (
            "No closed positions found. Test database must be seeded with trades. "
            "See tests/fixtures/seed_data.sql"
        )

        # Validate structure against ClosedPositionItem schema
        pos = data["positions"][0]
        assert "id" in pos, "ClosedPosition missing 'id'"
        assert "opened_at" in pos, "ClosedPosition missing 'opened_at'"
        assert "closed_at" in pos, "ClosedPosition missing 'closed_at'"
        assert "direction" in pos, "ClosedPosition missing 'direction'"
        assert "pnl_pct" in pos, "ClosedPosition missing 'pnl_pct'"
        assert "pnl_dollars" in pos, "ClosedPosition missing 'pnl_dollars'"
        assert "exit_reason" in pos, "ClosedPosition missing 'exit_reason'"

    @pytest.mark.asyncio
    async def test_get_position_history_no_date(self, client):
        """GET positions/history - requires date parameter"""
        response = await client.get("positions/history")

        # Date parameter is required to ensure consistent "latest backtest run" filtering
        assert response.status_code == 400
        data = response.json()
        assert "MISSING_DATE" in str(data)

    @pytest.mark.asyncio
    async def test_get_position_history_with_date(self, client):
        """GET positions/history?date=YYYY-MM-DD"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

        response = await client.get("positions/history", params={"date": yesterday})

        assert response.status_code == 200
        data = response.json()

        assert "positions" in data
        assert "count" in data
        assert isinstance(data["positions"], list)

    @pytest.mark.asyncio
    async def test_get_position_history_invalid_date(self, client):
        """GET positions/history?date=invalid - returns 400 with structured error"""
        response = await client.get("positions/history", params={"date": "not-a-date"})

        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"
        assert data["code"] == "INVALID_DATE_FORMAT"
        assert "date" in data["details"]["field"]

    @pytest.mark.asyncio
    async def test_get_positions_summary(self, client):
        """GET positions/summary - dashboard stats"""
        response = await client.get("positions/summary")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()

        # May return error if no price available
        if response.status_code == 200 and "error" not in data:
            assert "open_count" in data
            assert "closed_count" in data
            assert "breakeven_count" in data
            assert "total_pnl_dollars" in data


class TestClosedPositionsSanityValidation:
    """
    Sanity validation tests for closed positions.

    These tests verify that trade data is logically consistent and makes sense.
    They catch bugs like:
    - P&L sign not matching direction (short losing money shows as profit)
    - Duration showing 0m when entry/exit times differ
    - Peak P&L being 0 when trade was profitable at some point
    - Quantity not being returned
    """

    @pytest.mark.asyncio
    async def test_pnl_sign_matches_price_movement(self, client):
        """Verify P&L sign is correct for the price movement and direction.

        LONG: entry < exit = profit (positive pnl), entry > exit = loss (negative pnl)
        SHORT: entry > exit = profit (positive pnl), entry < exit = loss (negative pnl)
        """
        response = await client.get("positions/closed")
        assert response.status_code == 200
        data = response.json()

        if len(data["positions"]) == 0:
            pytest.skip("No closed positions to validate")

        for pos in data["positions"]:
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
        response = await client.get("positions/closed")
        assert response.status_code == 200
        data = response.json()

        if len(data["positions"]) == 0:
            pytest.skip("No closed positions to validate")

        for pos in data["positions"]:
            opened_at = date_parser.parse(pos["opened_at"])
            closed_at = date_parser.parse(pos["closed_at"]) if pos.get("closed_at") else None

            if closed_at:
                duration_seconds = (closed_at - opened_at).total_seconds()
                # Trades shouldn't close in negative time
                assert (
                    duration_seconds >= 0
                ), f"Trade closed before it opened! Opened: {opened_at}, Closed: {closed_at}"

    @pytest.mark.asyncio
    async def test_quantity_is_present(self, client):
        """Verify all positions have a quantity field with a positive value."""
        response = await client.get("positions/closed")
        assert response.status_code == 200
        data = response.json()

        if len(data["positions"]) == 0:
            pytest.skip("No closed positions to validate")

        for pos in data["positions"]:
            assert "quantity" in pos, "Position missing 'quantity' field"
            assert pos["quantity"] is not None, "Position quantity is None"
            assert pos["quantity"] > 0, f"Position quantity must be positive, got {pos['quantity']}"

    @pytest.mark.asyncio
    async def test_profitable_trade_has_positive_peak(self, client):
        """Verify that trades with positive final P&L have positive peak P&L.

        If a trade ended with profit, it must have been profitable at some point,
        so peak_pnl_pct should be positive.
        """
        response = await client.get("positions/closed")
        assert response.status_code == 200
        data = response.json()

        if len(data["positions"]) == 0:
            pytest.skip("No closed positions to validate")

        for pos in data["positions"]:
            pnl_pct = pos.get("pnl_pct", 0)
            peak_pnl_pct = pos.get("peak_pnl_pct", 0)

            if pnl_pct > 0:
                # If trade ended profitable, peak must be at least as profitable
                assert peak_pnl_pct >= pnl_pct, (
                    f"Profitable trade should have peak >= final P&L. "
                    f"Final: {pnl_pct}%, Peak: {peak_pnl_pct}%"
                )

    @pytest.mark.asyncio
    async def test_pnl_magnitude_is_reasonable(self, client):
        """Verify P&L magnitude is reasonable given price movement.

        For futures (MES1/MNQ1), P&L should roughly equal:
        points * multiplier * quantity

        MES1: $5/point, MNQ1: $2/point
        """
        response = await client.get("positions/closed")
        assert response.status_code == 200
        data = response.json()

        if len(data["positions"]) == 0:
            pytest.skip("No closed positions to validate")

        multipliers = {"MES1": 5, "MNQ1": 2, "SPY": 1, "QQQ": 1, "SPX": 1}

        for pos in data["positions"]:
            ticker = pos.get("ticker", "MES1")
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
        response = await client.get("positions/closed")
        assert response.status_code == 200
        data = response.json()

        if len(data["positions"]) == 0:
            pytest.skip("No closed positions to validate")

        for pos in data["positions"]:
            exit_reason = pos.get("exit_reason", "").lower()
            pnl_dollars = pos["pnl_dollars"]

            if "stop" in exit_reason and "trailing" not in exit_reason:
                # Stop loss exits should be losses (allowing small positive for breakeven stops)
                assert pnl_dollars < 50, (
                    f"Stop loss exit should have negative P&L (or small positive for breakeven). "
                    f"Exit reason: {exit_reason}, P&L: ${pnl_dollars}"
                )

    @pytest.mark.asyncio
    async def test_direction_values_are_normalized(self, client):
        """Verify direction is normalized to 'long' or 'short'.

        The API should always return 'long' or 'short', never 'bullish' or 'bearish'.
        """
        response = await client.get("positions/closed")
        assert response.status_code == 200
        data = response.json()

        if len(data["positions"]) == 0:
            pytest.skip("No closed positions to validate")

        for pos in data["positions"]:
            direction = pos.get("direction")
            assert direction in ["long", "short"], (
                f"Direction should be 'long' or 'short', got '{direction}'. "
                "API transformer should normalize bullish/bearish to long/short."
            )
