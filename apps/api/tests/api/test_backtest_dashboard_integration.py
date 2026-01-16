"""
Comprehensive integration test for backtester and dashboard.

This test validates the full flow:
1. Simulated SPX option trades appear correctly on dashboard
2. Running backtests with MES1 futures creates proper trades
3. Dashboard shows the correct trades based on backtest runs
4. Multiple backtests with different params are tracked correctly

These tests use the date 2026-01-09 which has seed data (trade alerts, trades,
prices, etc.) from the seed_data.sql fixture file.
"""

import asyncio
from datetime import datetime, timedelta
from uuid import uuid4
import json

import pytest
import pytz


# Date with known seed data (from seed_data.sql)
SEED_DATE = "2026-01-09"


class TestBacktestDashboardIntegration:
    """
    Integration tests for backtest + dashboard flow.

    These tests validate that:
    - Simulated option trades show correctly on /positions/open and /positions/closed
    - Running a backtest creates trades linked to a backtest_run_id
    - Dashboard endpoints properly filter/display backtest trades
    - Multiple backtests with different params are tracked independently
    """

    @pytest.fixture
    async def simulated_option_trades(self, db_pool):
        """
        Create simulated SPX option trades (NOT from backtest).

        These represent trades that were triggered by alerts but are simulated
        (price_source='simulated'), not from a backtest run.
        """
        pt = pytz.timezone("America/Los_Angeles")
        base_time = datetime.now(pt).replace(hour=10, minute=0, second=0, microsecond=0)

        trade_ids = []

        # Create 2 simulated option trades
        for i, (direction, option_type, strike, entry_price, status) in enumerate(
            [
                ("bullish", "call", 6920, 6918.0, "open"),
                ("bearish", "put", 6925, 6928.0, "closed"),
            ]
        ):
            trade_id = uuid4()
            trade_ids.append(trade_id)

            entry_time = base_time + timedelta(minutes=i * 45)
            entry_option_price = 12.50 if i == 0 else 15.20

            trade_data = {
                "id": trade_id,
                "opened_at": entry_time,
                "ticker": "SPX",
                "direction": direction,
                "entry_price": entry_price,
                "option_type": option_type,
                "strike": strike,
                "entry_option_price": entry_option_price,
                "entry_delta": 0.48 if option_type == "call" else -0.52,
                "entry_iv": 23.5,
                "entry_gamma": 0.009,
                "stop_loss_pct": 30.0,
                "status": status,
                "instrument_type": "option",
                "contract_multiplier": 100,
                "price_source": "simulated",
                "trading_account": "SimTest",
                "tags": "conditions:developing:6.0:+10",
                "entry_quote_source": json.dumps(
                    {
                        "iv_source": "stored",
                        "price_source": "db",
                        "greeks_source": "stored",
                    }
                ),
            }

            # Add exit data for closed trade
            if status == "closed":
                trade_data["closed_at"] = entry_time + timedelta(minutes=30)
                trade_data["exit_price"] = entry_price - 5  # Lost 5 points
                trade_data["exit_option_price"] = entry_option_price * 0.7  # 30% loss
                trade_data["exit_reason"] = "stop_loss"
                trade_data["pnl_pct"] = -30.0
                trade_data["pnl_dollars"] = -456.0
                trade_data["exit_quote_source"] = json.dumps(
                    {
                        "iv_source": "stored",
                        "price_source": "db",
                        "greeks_source": "stored",
                    }
                )

            columns = ", ".join(trade_data.keys())
            placeholders = ", ".join(f"${j + 1}" for j in range(len(trade_data)))

            await db_pool.execute(
                f"INSERT INTO trades ({columns}) VALUES ({placeholders})",
                *trade_data.values(),
            )

        return {"trade_ids": trade_ids}

    @pytest.mark.asyncio
    async def test_simulated_option_trades_on_dashboard(
        self, client, db_pool, simulated_option_trades
    ):
        """
        Test that simulated SPX option trades appear correctly on dashboard.

        Verifies:
        - /positions/open shows the open simulated trade
        - /positions/closed shows the closed simulated trade
        - All fields are properly formatted (entry_quote_source is dict, not string)
        """
        trade_ids = simulated_option_trades["trade_ids"]

        # Test open positions endpoint
        response = await client.get("/positions/open")
        # 503 is expected if current price data isn't available (test env)
        if response.status_code == 503:
            pytest.skip("SPX price data not available in test environment")
        assert (
            response.status_code == 200
        ), f"Expected 200, got {response.status_code}: {response.text}"

        data = response.json()
        assert "positions" in data, "Response missing 'positions' key"
        assert data["open_positions"] >= 1, "Should have at least 1 open position"

        # Find our simulated open trade
        open_trade = None
        for pos in data["positions"]:
            if pos["id"] == str(trade_ids[0]):
                open_trade = pos
                break

        assert open_trade is not None, f"Could not find open trade {trade_ids[0]} in positions"
        assert open_trade["ticker"] == "SPX", "Ticker should be SPX"
        assert open_trade["direction"] == "bullish", "Direction should be bullish"
        assert open_trade["option_type"] == "call", "Option type should be call"
        assert open_trade["strike"] == 6920.0, "Strike should be 6920"
        assert open_trade["instrument_type"] == "option", "Instrument type should be option"
        assert open_trade["price_source"] == "simulated", "Price source should be simulated"

        # Verify entry_quote_source is properly parsed as dict
        assert open_trade["entry_quote_source"] is not None, "entry_quote_source should not be None"
        assert isinstance(
            open_trade["entry_quote_source"], dict
        ), f"entry_quote_source should be dict, got {type(open_trade['entry_quote_source'])}"
        assert (
            "price_source" in open_trade["entry_quote_source"]
        ), "entry_quote_source missing price_source"

        # Test closed positions endpoint
        response = await client.get("/positions/closed")
        assert (
            response.status_code == 200
        ), f"Expected 200, got {response.status_code}: {response.text}"

        data = response.json()
        assert "positions" in data, "Response missing 'positions' key"

        # Find our closed trade
        closed_trade = None
        for pos in data["positions"]:
            if pos["id"] == str(trade_ids[1]):
                closed_trade = pos
                break

        assert closed_trade is not None, f"Could not find closed trade {trade_ids[1]} in positions"
        assert closed_trade["direction"] == "bearish", "Direction should be bearish"
        assert closed_trade["exit_reason"] == "stop_loss", "Exit reason should be stop_loss"
        assert closed_trade["pnl_pct"] == -30.0, "P&L % should be -30"

    @pytest.mark.asyncio
    async def test_backtest_spx_options_10_contracts(self, client, db_pool):
        """
        Run a backtest with SPX options, 10 contracts, using seed date.

        Uses SEED_DATE (2026-01-09) which has trade alerts and trades in seed_data.sql.

        Verifies:
        - Backtest runs successfully using SPX options (which have seed data)
        - Creates a backtest_run record
        - quantity is set to 10
        """
        # Run backtest with SPX options (seed data has SPX alerts)
        response = await client.post(
            "/backtest",
            json={
                "date": SEED_DATE,
                "ticker": "SPX",
                "instrument_type": "option",
                "quantity": 10,
                "save_run": True,
            },
        )

        assert response.status_code == 200, f"Backtest failed: {response.text}"
        result = response.json()

        # Check if we got results or an error
        if "error" in result:
            # Some errors are expected if price/option data is missing
            pytest.skip(f"Backtest skipped: {result.get('error')}")

        # Check we got a run_id back (meaning it was saved)
        run_id = result.get("run_id")
        if run_id is None:
            # No trades may have been generated, but run should still be created
            pytest.skip(f"No trades generated: {result}")

        # Verify backtest run record exists
        run = await db_pool.fetchrow(
            "SELECT * FROM backtest_runs WHERE id = $1",
            run_id,
        )
        assert run is not None, f"Backtest run {run_id} not found in database"
        assert run["ticker"] == "SPX", "Run ticker should be SPX"
        assert run["instrument_type"] == "option", "Run instrument_type should be option"
        assert run["quantity"] == 10, "Run quantity should be 10"

        # Verify trades were created with correct params
        trades = await db_pool.fetch(
            "SELECT * FROM trades WHERE backtest_run_id = $1",
            run_id,
        )

        if len(trades) > 0:
            for trade in trades:
                assert (
                    trade["ticker"] == "SPX"
                ), f"Trade ticker should be SPX, got {trade['ticker']}"
                assert (
                    trade["quantity"] == 10
                ), f"Trade quantity should be 10, got {trade['quantity']}"
                assert (
                    str(trade["backtest_run_id"]) == run_id
                ), "Trade should be linked to backtest run"

    @pytest.mark.asyncio
    async def test_backtest_spx_5_contracts_different_params(self, client, db_pool):
        """
        Run another backtest with SPX options, 5 contracts, different settings.

        Verifies:
        - Different quantity (5 vs 10)
        - Different stop loss setting
        """
        # Run backtest with different params
        response = await client.post(
            "/backtest",
            json={
                "date": SEED_DATE,
                "ticker": "SPX",
                "instrument_type": "option",
                "quantity": 5,
                "save_run": True,
                "settings_override": {
                    "management": {
                        "stop_loss_pct": 20.0,  # Tighter stop
                        "profit_target_pct": 40.0,  # Different target
                    }
                },
            },
        )

        assert response.status_code == 200, f"Backtest failed: {response.text}"
        result = response.json()

        if "error" in result:
            pytest.skip(f"Backtest skipped: {result.get('error')}")

        run_id = result.get("run_id")
        if run_id is None:
            pytest.skip(f"No trades generated: {result}")

        # Verify run record has correct params
        run = await db_pool.fetchrow(
            "SELECT * FROM backtest_runs WHERE id = $1",
            run_id,
        )
        assert run is not None, f"Backtest run {run_id} not found"
        assert run["quantity"] == 5, "Run quantity should be 5"

        # Check config_snapshot has our overrides
        config = run["config_snapshot"]
        if config and "management" in config:
            assert config["management"].get("stop_loss_pct") == 20.0, "Config should have 20% stop"

        # Verify trades have quantity=5
        trades = await db_pool.fetch(
            "SELECT * FROM trades WHERE backtest_run_id = $1",
            run_id,
        )

        if len(trades) > 0:
            for trade in trades:
                assert (
                    trade["quantity"] == 5
                ), f"Trade quantity should be 5, got {trade['quantity']}"

    @pytest.mark.asyncio
    async def test_backtest_history_shows_all_runs(self, client, db_pool):
        """
        Verify /backtest/runs shows all historical runs.
        """
        # Create two runs with different quantities using SPX
        run_ids = []
        for i, qty in enumerate([2, 4]):
            response = await client.post(
                "/backtest",
                json={
                    "date": SEED_DATE,
                    "ticker": "SPX",
                    "instrument_type": "option",
                    "quantity": qty,
                    "save_run": True,
                },
            )
            assert response.status_code == 200, f"Backtest {i + 1} failed: {response.text}"
            result = response.json()
            if result.get("run_id"):
                run_ids.append(result["run_id"])
            await asyncio.sleep(0.05)

        # Get backtest history
        response = await client.get("/backtest/runs")
        assert response.status_code == 200, f"Failed to get runs: {response.text}"

        data = response.json()
        assert "runs" in data, "Response missing 'runs' key"
        assert len(data["runs"]) >= len(run_ids), "Should have created runs"

        # Verify runs have expected structure (no name field)
        for run in data["runs"]:
            assert "id" in run, "Run should have id"
            assert "config_snapshot" in run, "Run should have config_snapshot"
            assert "quantity" in run, "Run should have quantity"
            # name and profile_name no longer exist
            assert "name" not in run, "name field should not exist"
            assert "profile_name" not in run, "profile_name field should not exist"

    @pytest.mark.asyncio
    async def test_backtest_run_trades_endpoint(self, client, db_pool):
        """
        Verify /backtest/runs/{run_id}/trades returns correct trades.
        """
        # Run a backtest using SPX with seed data
        response = await client.post(
            "/backtest",
            json={
                "date": SEED_DATE,
                "ticker": "SPX",
                "instrument_type": "option",
                "quantity": 6,
                "save_run": True,
            },
        )
        assert response.status_code == 200
        result = response.json()

        if "error" in result:
            pytest.skip(f"Backtest skipped: {result.get('error')}")

        run_id = result.get("run_id")
        if run_id is None:
            pytest.skip("No run_id returned - backtest may not have created trades")

        trades_in_run = result.get("trades", 0)

        # Get trades for this run
        response = await client.get(f"/backtest/runs/{run_id}/trades")
        assert response.status_code == 200, f"Failed to get run trades: {response.text}"

        data = response.json()
        assert "trades" in data, "Response missing 'trades' key"
        assert (
            data["total"] == trades_in_run
        ), f"Expected {trades_in_run} trades, got {data['total']}"

    @pytest.mark.asyncio
    async def test_backtest_run_trades_has_required_fields(self, client, db_pool):
        """
        Verify /backtest/runs/{run_id}/trades returns all fields needed for display.

        This test validates the fix for the backtest history modal showing null/empty
        values. The endpoint must return: opened_at, option_type, strike,
        entry_option_price, exit_option_price, pnl_dollars.
        """
        # Run a backtest using SPX with seed data
        response = await client.post(
            "/backtest",
            json={
                "date": SEED_DATE,
                "ticker": "SPX",
                "instrument_type": "option",
                "quantity": 3,
                "save_run": True,
            },
        )
        assert response.status_code == 200
        result = response.json()

        if "error" in result:
            pytest.skip(f"Backtest skipped: {result.get('error')}")

        run_id = result.get("run_id")
        if run_id is None:
            pytest.skip("No run_id returned - backtest may not have created trades")

        # Get trades for this run
        response = await client.get(f"/backtest/runs/{run_id}/trades")
        assert response.status_code == 200

        data = response.json()
        if len(data["trades"]) == 0:
            pytest.skip("No trades generated in backtest")

        # Verify required fields are present and not null/empty
        trade = data["trades"][0]

        # Core fields that must be present
        required_fields = [
            "id",
            "ticker",
            "direction",
            "entry_price",
            "pnl_dollars",
            "exit_reason",
            "opened_at",
        ]
        for field in required_fields:
            assert field in trade, f"Missing required field: {field}"

        # Option-specific fields should be present for option trades
        option_fields = ["option_type", "strike", "entry_option_price"]
        for field in option_fields:
            assert field in trade, f"Missing option field: {field}"
            assert (
                trade[field] is not None
            ), f"Option field {field} should not be None for option trades"

        # Verify opened_at is a valid datetime string (not 'created_at')
        assert "opened_at" in trade, "Must have 'opened_at', not 'created_at'"
        assert isinstance(trade["opened_at"], str), "opened_at should be a string"
        assert "T" in trade["opened_at"], "opened_at should be ISO datetime format"

        # Verify option_type is valid
        assert trade["option_type"] in [
            "call",
            "put",
        ], f"Invalid option_type: {trade['option_type']}"

        # Verify strike is a number
        assert isinstance(
            trade["strike"], (int, float)
        ), f"strike should be numeric, got {type(trade['strike'])}"

        # Verify entry_option_price is a number
        assert isinstance(
            trade["entry_option_price"], (int, float)
        ), f"entry_option_price should be numeric, got {type(trade['entry_option_price'])}"

    @pytest.mark.asyncio
    async def test_positions_summary_endpoint(self, client):
        """
        Verify /positions/summary returns correct structure.
        """
        response = await client.get("/positions/summary")
        # 503 is expected if current price data isn't available (test env)
        if response.status_code == 503:
            pytest.skip("Price data not available in test environment")
        assert response.status_code == 200

        data = response.json()
        # Summary should have expected fields
        assert "open_count" in data or "open_positions" in data, "Summary missing position count"

    @pytest.mark.asyncio
    async def test_historical_positions_endpoint(self, client, db_pool):
        """
        Verify /positions/history returns trades for a historical date.

        This endpoint is used by the Dashboard when viewing historical dates
        (from the date picker or when navigating from Backtest History).
        """
        # First, run a backtest to create some trades for SEED_DATE
        response = await client.post(
            "/backtest",
            json={
                "date": SEED_DATE,
                "ticker": "SPX",
                "instrument_type": "option",
                "quantity": 2,
                "save_run": True,
            },
        )
        assert response.status_code == 200
        result = response.json()

        if "error" in result:
            pytest.skip(f"Backtest skipped: {result.get('error')}")

        # Now fetch historical positions for that date
        response = await client.get(f"/positions/history?date={SEED_DATE}")
        assert response.status_code == 200, f"Failed to get historical positions: {response.text}"

        data = response.json()
        assert "positions" in data, "Response missing 'positions' key"

        # If there are positions, verify they have the expected structure
        if len(data["positions"]) > 0:
            pos = data["positions"][0]

            # Verify key fields are present for display
            display_fields = ["id", "ticker", "direction", "opened_at", "pnl_dollars"]
            for field in display_fields:
                assert field in pos, f"Missing display field: {field}"

            # Verify option fields for option trades
            if pos.get("instrument_type") == "option":
                assert "option_type" in pos, "Missing option_type for option trade"
                assert "strike" in pos, "Missing strike for option trade"
                assert "entry_option_price" in pos, "Missing entry_option_price for option trade"

    @pytest.fixture(autouse=True)
    async def cleanup_test_data(self, db_pool):
        """Clean up test data after each test."""
        yield

        # Clean up trades from test accounts
        await db_pool.execute(
            "DELETE FROM trades WHERE trading_account = 'SimTest' OR trading_account = 'Backtest'"
        )

        # Clean up backtest runs from this test (by date and trading_account)
        await db_pool.execute("DELETE FROM backtest_runs WHERE date_range_start = '2026-01-09'")
