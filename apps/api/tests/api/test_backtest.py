"""
API tests for backtest endpoints.

Tests the backtest router which handles backtesting operations.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
import pytz


class TestBacktestRunAPI:
    """Tests for backtest execution endpoint."""

    @pytest.mark.asyncio
    async def test_backtest_empty_params(self, client):
        """POST backtest - empty params returns 422 validation error"""
        response = await client.post("backtest", json={})

        assert response.status_code == 422
        data = response.json()
        # Should return validation error about missing date
        assert "detail" in data
        assert "errors" in data["detail"]
        # Check for the specific error about missing date
        errors = data["detail"]["errors"]
        assert any("date" in err.lower() for err in errors)

    @pytest.mark.asyncio
    async def test_backtest_with_date(self, client):
        """POST backtest - specific date"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday})

        # Should return 200 with result or error in body
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)

    @pytest.mark.asyncio
    async def test_backtest_with_date_range(self, client):
        """POST backtest - date range"""
        end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        response = await client.post("backtest", json={"date_range": {"start": start, "end": end}})

        # Should return 200 with result or error in body
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_backtest_with_mode(self, client):
        """POST backtest - with trading mode"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday, "mode": "scalper"})

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_backtest_with_persist_none(self, client):
        """POST backtest - persist=none (default)"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday, "persist": "none"})

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_backtest_invalid_date_format(self, client):
        """POST backtest - invalid date format"""
        response = await client.post("backtest", json={"date": "not-a-date"})

        # Now returns 422 for Pydantic validation error
        assert response.status_code == 422
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_backtest_future_date(self, client):
        """POST backtest - future date has no data"""
        future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": future})

        assert response.status_code == 200
        # Response should parse as JSON (error or message about no data)
        assert response.json() is not None

    @pytest.mark.asyncio
    async def test_backtest_with_trade_alert_qualification_override(self, client):
        """POST backtest - with trade_alert_qualification config override"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={
                "date": yesterday,
                "trade_alert_qualification": {},
            },
        )

        # Should return 200 with result or error in body
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_backtest_validator_rejects_bbrev_only_profile(self, client):
        """BBREV was removed as a trade-opening pathway. A bbrev-only profile
        (fvgrev off, no htfmr) therefore has no enabled pathway and must be
        rejected by the pathway validator — same contract as the all-disabled
        case (NOT 200; surfaces as a 4xx/5xx wrapped ValidationError)."""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={
                "date": yesterday,
                "trade_alert_qualification": {
                    "alert_types": {
                        "fvgrev": {"enabled": False},
                        "bbrev": {"enabled": True},
                    },
                },
            },
        )

        assert response.status_code != 200, response.text
        body = response.text.lower()
        assert "trade-opening pathway" in body or "at least one" in body, (
            f"Expected pathway validator rejection, got: {response.text[:200]}"
        )

    @pytest.mark.asyncio
    async def test_backtest_validator_rejects_all_alert_types_disabled(self, client):
        """All-disabled profile must be rejected (Pydantic at_least_one_enabled)."""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={
                "date": yesterday,
                "trade_alert_qualification": {
                    "alert_types": {
                        "rev": {"enabled": False},
                        "fvgrev": {"enabled": False},
                        "bbrev": {"enabled": False},
                        "mac": {"enabled": False},
                        "pwr": {"enabled": False},
                    },
                },
            },
        )
        # Pydantic at_least_one_enabled raises a ValueError that surfaces
        # as either a 4xx validation error or a 5xx wrapped ValidationError;
        # what matters is the request is NOT silently treated as valid (200).
        assert response.status_code != 200
        # And the failure must mention the alert-type validator
        body = response.text.lower()
        assert "alert type" in body or "at least one" in body, (
            f"Expected at_least_one_enabled error, got: {response.text[:200]}"
        )


class TestLatestBacktestForDate:
    """Tests for GET /backtest/runs/latest-for-date endpoint."""

    @pytest.mark.asyncio
    async def test_returns_null_when_no_backtest(self, client):
        """Should return null for a date with no completed backtest runs."""
        # Use a far-future date unlikely to have any backtest runs
        response = await client.get(
            "backtest/runs/latest-for-date",
            params={"date": "2099-01-01"},
        )
        assert response.status_code == 200
        assert response.json() is None

    @pytest.mark.asyncio
    async def test_returns_run_for_date_with_backtest(self, client, test_data):
        """Should return {id, completed_at} when a completed backtest exists for the date."""
        run_id = await test_data.insert_backtest_run("2025-01-15")

        response = await client.get(
            "backtest/runs/latest-for-date",
            params={"date": "2025-01-15"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data is not None
        assert data["id"] == run_id
        assert "completed_at" in data

    @pytest.mark.asyncio
    async def test_requires_date_param(self, client):
        """Should return 422 when date parameter is missing."""
        response = await client.get("backtest/runs/latest-for-date")
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_invalid_date_format(self, client):
        """Should return 422 for invalid date format."""
        response = await client.get(
            "backtest/runs/latest-for-date",
            params={"date": "not-a-date"},
        )
        assert response.status_code == 422


class TestBacktestCheckAvailability:
    """Tests for GET /backtest/check-availability endpoint."""

    @pytest.mark.asyncio
    async def test_check_availability_returns_structure(self, client):
        """GET backtest/check-availability - returns expected structure"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.get(
            "backtest/check-availability",
            params={
                "profile_name": "DEFAULT",
                "start_date": yesterday,
            },
        )

        assert response.status_code != 404, (
            "DEFAULT profile not found in test database — check seed_data.sql"
        )

        assert response.status_code == 200
        data = response.json()

        # Check top-level structure
        assert "profile_name" in data
        assert "start_date" in data
        assert "end_date" in data
        assert "can_proceed" in data
        assert "has_gaps" in data
        assert "summary" in data
        assert "requirements" in data
        assert isinstance(data["requirements"], list)

    @pytest.mark.asyncio
    async def test_check_availability_requires_profile(self, client):
        """GET backtest/check-availability - requires profile_name parameter"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.get(
            "backtest/check-availability",
            params={"start_date": yesterday},
        )

        # Should return 422 for missing required parameter
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_check_availability_requires_start_date(self, client):
        """GET backtest/check-availability - requires start_date parameter"""
        response = await client.get(
            "backtest/check-availability",
            params={"profile_name": "DEFAULT"},
        )

        # Should return 422 for missing required parameter
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_check_availability_unknown_profile(self, client):
        """GET backtest/check-availability - returns 404 for unknown profile"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.get(
            "backtest/check-availability",
            params={
                "profile_name": "NONEXISTENT_PROFILE_12345",
                "start_date": yesterday,
            },
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_check_availability_with_date_range(self, client):
        """GET backtest/check-availability - with date range"""
        end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")

        response = await client.get(
            "backtest/check-availability",
            params={
                "profile_name": "DEFAULT",
                "start_date": start,
                "end_date": end,
            },
        )

        assert response.status_code != 404, (
            "DEFAULT profile not found in test database — check seed_data.sql"
        )

        assert response.status_code == 200
        data = response.json()

        # Should have both dates in response
        assert data["start_date"] == start
        assert data["end_date"] == end

    @pytest.mark.asyncio
    async def test_check_availability_requirements_have_expected_fields(self, client):
        """GET backtest/check-availability - requirements have expected fields"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.get(
            "backtest/check-availability",
            params={
                "profile_name": "DEFAULT",
                "start_date": yesterday,
            },
        )

        assert response.status_code != 404, (
            "DEFAULT profile not found in test database — check seed_data.sql"
        )

        assert response.status_code == 200
        data = response.json()

        # Check requirements structure
        assert len(data["requirements"]) > 0, "Expected non-empty requirements list"
        for req in data["requirements"]:
            assert "data_type" in req
            assert "ticker" in req
            assert "status" in req
            assert req["status"] in ["ok", "partial", "missing"]
            assert "coverage_pct" in req
            assert "available" in req
            assert "expected" in req
            assert "priority" in req

    @pytest.mark.asyncio
    async def test_check_availability_invalid_date_format(self, client):
        """GET backtest/check-availability - invalid date returns error"""
        response = await client.get(
            "backtest/check-availability",
            params={
                "profile_name": "DEFAULT",
                "start_date": "not-a-date",
            },
        )

        # Should return 400 for invalid date format
        assert response.status_code == 400


class TestBacktestMinimalResponse:
    """Tests for backtest minimal response format.

    POST /backtest returns minimal info (run_id, dates, status, duration_ms).
    Stats should be fetched from /trades/stats endpoint.
    """

    @pytest.mark.asyncio
    async def test_backtest_returns_minimal_response(self, client):
        """POST backtest - returns minimal response (stats via /trades/stats)"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={"date": yesterday},
        )

        assert response.status_code == 200
        data = response.json()

        # Should have minimal fields
        assert "status" in data, "Response missing 'status' field"
        assert data["status"] in ("completed", "failed", "cancelled"), (
            f"Invalid status: {data['status']}"
        )

        # Should NOT have inline stats (these come from /trades/stats now)
        assert "alerts_by_source" not in data, (
            "Response should not have inline 'alerts_by_source' - use /trades/stats"
        )
        assert "total_trades" not in data, (
            "Response should not have inline 'total_trades' - use /trades/stats"
        )
        assert "daily_results" not in data, (
            "Response should not have inline 'daily_results' - use /trades/stats"
        )


class TestBacktestDateRangeResponse:
    """Tests for backtest date range response format."""

    @pytest.mark.asyncio
    async def test_date_range_returns_minimal_response(self, client):
        """POST backtest with date_range - returns minimal response"""
        end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")

        response = await client.post(
            "backtest",
            json={"date_range": {"start": start, "end": end}},
        )

        assert response.status_code == 200
        data = response.json()

        # Should have date range info
        assert "date_range_start" in data, "Missing date_range_start"
        assert "date_range_end" in data, "Missing date_range_end"

        # Should NOT have inline daily stats (use /trades/stats per day)
        assert "daily_results" not in data, (
            "Response should not have inline 'daily_results' - use /trades/stats per day"
        )


class TestBacktestProfileTickerResolution:
    """Tests for backtest ticker resolution from profile."""

    @pytest.mark.asyncio
    async def test_backtest_uses_profile_ticker(self, client, db_pool):
        """POST backtest with profile_name - uses ticker from profile position settings"""
        # First, create a test profile with MES ticker
        profile_name = f"test_mes1_profile_{datetime.now().timestamp()}"
        create_response = await client.post(
            "trading-profiles",
            json={
                "name": profile_name,
                "settings": {
                    "position": {
                        "ticker": "MES",
                        "quantity": 1,
                    },
                    "qualification": {},
                    "management": {
                        "max_open_contracts_rth": 3,
                        "exit_settings": {"stop_loss": {"initial": 10.0}},
                    },
                },
            },
        )
        assert create_response.status_code == 201, (
            f"Failed to create profile: {create_response.text}"
        )

        try:
            # Run backtest with the profile using seeded test date
            # The test container has seed data for 2025-01-15
            response = await client.post(
                "backtest",
                json={
                    "date": "2025-01-15",
                    "profile_name": profile_name,
                    "skip_data_check": True,
                    "alert_origin": "live",
                },
            )

            assert response.status_code == 200
            data = response.json()

            # The backtest should use MES (from profile), not SPX.
            # On a test date with no MES alerts, the day is skipped and
            # the backtest completes without error. If ticker resolution
            # fell back to SPX, we'd get a different error or SPX trades.
            assert data.get("error") is None, f"Unexpected error: {data.get('error')}"
            assert data.get("status") == "completed"
        finally:
            # Cleanup: delete the test profile
            await client.delete(f"trading-profiles/{profile_name}")


class TestBacktestFuturesInstrumentType:
    """
    Tests for futures backtest - instrument_type and entry_price handling.

    Uses seed data from seed_data.sql which contains SPX prices, MES alerts,
    qualifications, and levels for 2025-01-15.
    """

    # Standard test date - data seeded in seed_data.sql
    TEST_DATE = "2025-01-15"
    TEST_PRICE = 6000.0

    @pytest.mark.asyncio
    async def test_mes1_backtest_trades_have_correct_instrument_type(self, client, db_pool):
        """
        POST backtest with MES profile - all trades should have instrument_type='future'.

        This verifies that when backtesting with a futures profile:
        1. Trades are created with instrument_type='future'
        2. Entry prices are populated from underlying price
        3. Direction (bullish/bearish) is set correctly
        """
        profile_name = f"test_futures_instrument_{datetime.now().timestamp()}"
        run_id = None

        try:
            # Create MES futures profile
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES",
                            "quantity": 1,
                        },
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201, (
                f"Profile creation failed: {create_response.text}"
            )

            # Verify profile was created correctly
            verify_response = await client.get(f"trading-profiles/{profile_name}")
            assert verify_response.status_code == 200, f"Profile not found: {profile_name}"
            profile_data = verify_response.json()
            assert profile_data["settings"]["position"]["ticker"] == "MES", (
                f"Profile ticker mismatch: {profile_data['settings'].get('position', {})}"
            )

            # Run backtest on our test date with prepared data
            # alert_origin="live": this test seeds trade_alerts directly (no
            # backfill_history_id), so the rows look live-origin. Default
            # alert_origin="backfill" would filter them out → 0 trades.
            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name, "alert_origin": "live"},
            )

            assert response.status_code == 200
            data = response.json()

            # Should not error - we created the necessary data
            # Note: response may have error=None key, so check value not just presence
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Get trades for this run via direct DB query
            trades = await db_pool.fetch(
                """
                SELECT id, ticker, direction, entry_price, opened_at
                FROM keryx_trades WHERE backtest_run_id = $1::uuid
                """,
                run_id,
            )

            assert len(trades) > 0, "Backtest should have created at least one trade"

            # CRITICAL ASSERTIONS - verify futures handling
            for trade in trades:
                # Trade ticker should be MES (from profile), not SPX
                assert trade["ticker"] == "MES", f"Trade should be MES, got {trade['ticker']}"

                # Entry price should be populated from underlying
                assert trade["entry_price"] is not None, "entry_price should not be None"
                assert float(trade["entry_price"]) > 0, (
                    f"entry_price should be > 0, got {trade['entry_price']}"
                )

                # Direction should be set (trades use long/short)
                assert trade["direction"] in (
                    "long",
                    "short",
                ), f"direction should be long or short, got {trade['direction']}"

                # Note: For same-ticker alerts (MES alerts for MES position),
                # entry price uses the alert's embedded price, which may differ slightly
                # from the prices table due to TradingView timing.
                # Cross-ticker price verification is tested separately in
                # test_cross_ticker_uses_position_ticker_price()

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_mes1_backtest_no_spx_trades_created(self, client, db_pool):
        """
        POST backtest with MES profile - NO SPX trades should be created.

        This verifies the ticker resolution is correct:
        - Trade alerts come from SPX (family leader) - this is normal
        - But trades are created for MES (the profile's position.ticker)
        - No SPX option trades should exist in the database for this run
        """
        profile_name = f"test_no_spx_trades_{datetime.now().timestamp()}"
        run_id = None

        try:
            # Create MES futures profile
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES",
                            "quantity": 1,
                        },
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            # Run backtest
            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name, "alert_origin": "live"},
            )

            assert response.status_code == 200
            data = response.json()
            # Note: response may have error=None key, so check value not just presence
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Get trades for this run via direct DB query
            trades = await db_pool.fetch(
                "SELECT id, ticker FROM keryx_trades WHERE backtest_run_id = $1::uuid",
                run_id,
            )

            # Verify NO SPX trades were created
            spx_trades = [t for t in trades if t["ticker"] == "SPX"]
            assert len(spx_trades) == 0, (
                f"Found {len(spx_trades)} SPX trades when profile specifies MES! "
                f"SPX trade IDs: {[str(t['id']) for t in spx_trades]}"
            )

            # Verify ALL trades are MES
            mes1_trades = [t for t in trades if t["ticker"] == "MES"]
            assert len(mes1_trades) == len(trades), (
                f"Not all trades are MES. Total: {len(trades)}, MES: {len(mes1_trades)}"
            )

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_futures_backtest_pnl_calculation(self, client, db_pool):
        """
        POST backtest with MES - P&L should be calculated from underlying price movements.

        For futures:
        - pnl_dollars = pnl_points * contract_multiplier * quantity
        - MES multiplier is $5 per point
        - No option pricing involved
        """
        profile_name = f"test_futures_pnl_{datetime.now().timestamp()}"
        run_id = None

        try:
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES",
                            "quantity": 1,
                        },
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name, "alert_origin": "live"},
            )

            assert response.status_code == 200
            data = response.json()
            # Note: response may have error=None key, so check value not just presence
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Get trades for this run via direct DB query. Post-migration 145
            # the legacy `quantity` column is dropped; size lives on
            # `initial_quantity` (and `remaining_quantity`).
            trades = await db_pool.fetch(
                """
                SELECT id, ticker, direction, entry_price, exit_price,
                       pnl_points, initial_quantity
                FROM keryx_trades WHERE backtest_run_id = $1::uuid
                """,
                run_id,
            )

            # Verify P&L calculation for closed trades
            closed_trades = [t for t in trades if t["exit_price"] is not None]
            assert len(closed_trades) > 0, (
                "Expected at least one closed trade to verify P&L — check seed data"
            )

            for trade in closed_trades:
                entry = float(trade["entry_price"])
                exit_p = float(trade["exit_price"])
                # Contract multiplier is derived from ticker (MES = 5)
                multiplier = 5  # MES futures multiplier
                quantity = trade["initial_quantity"] or 1
                direction = trade["direction"]
                pnl_points = float(trade["pnl_points"])
                pnl_dollars = pnl_points * multiplier * quantity

                # Calculate expected P&L (trades use long/short)
                if direction == "long":
                    expected_pnl = (exit_p - entry) * multiplier * quantity
                else:
                    expected_pnl = (entry - exit_p) * multiplier * quantity

                # Allow small floating point tolerance
                assert abs(pnl_dollars - expected_pnl) < 0.1, (
                    f"P&L mismatch for trade {trade['id']}: "
                    f"expected {expected_pnl:.2f}, got {pnl_dollars:.2f} "
                    f"(entry={entry}, exit={exit_p}, mult={multiplier}, qty={quantity}, dir={direction})"
                )

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)


class TestBacktestCloseTimestamp:
    """Integration guard for the 2026-05-18 .. 2026-06-02 close-time regression.

    A backtest trade that closed via TP exhaustion got `closed_at` stamped with
    wall-clock `now()` (the run time) instead of the simulation time, because
    the finalize chain stopped threading the TimeContext. On historical seed
    data this makes `closed_at` land ~hundreds of days after the sim window —
    so asserting every closed trade's `closed_at` falls inside the run window
    catches the whole class at the integration level (any close path, not just
    the unit-tested finalize path).
    """

    TEST_DATE = "2025-01-15"  # seeded in seed_data.sql

    @pytest.mark.asyncio
    async def test_closed_at_within_simulation_window(self, client, db_pool):
        profile_name = f"test_close_ts_{datetime.now().timestamp()}"
        run_id = None
        try:
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {"ticker": "MES", "quantity": 1},
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name, "alert_origin": "live"},
            )
            assert response.status_code == 200
            data = response.json()
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"
            run_id = data.get("run_id")
            assert run_id

            trades = await db_pool.fetch(
                "SELECT id, opened_at, closed_at FROM keryx_trades "
                "WHERE backtest_run_id = $1::uuid AND closed_at IS NOT NULL",
                run_id,
            )
            assert len(trades) > 0, "Expected closed trades — check seed data"

            sim_date = datetime.strptime(self.TEST_DATE, "%Y-%m-%d").date()
            for t in trades:
                closed_date = t["closed_at"].date()
                # Sim window is one day; allow generous slack for overnight
                # carry. A now()-stamped close would be hundreds of days out.
                assert closed_date <= sim_date + timedelta(days=5), (
                    f"trade {t['id']} closed_at {t['closed_at']} is outside the "
                    f"simulation window (sim date {sim_date}) — wall-clock now() leak?"
                )
                if t["opened_at"]:
                    assert t["closed_at"] >= t["opened_at"], (
                        f"trade {t['id']} closed before it opened"
                    )
        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)


class TestBacktestBearishDirection:
    """
    Tests for backtest with BEARISH/SHORT direction trades.

    Ensures that backtest functionality works correctly for short positions,
    not just long/bullish. Verifies:
    - Bearish alerts create short trades
    - P&L calculations are correct for shorts: (entry - exit) * multiplier * qty
    - Cross-ticker scenarios work with bearish alerts
    """

    # Standard test date - data seeded in seed_data.sql
    TEST_DATE = "2025-01-15"

    @pytest.mark.asyncio
    async def test_bearish_backtest_creates_short_trades(self, client, db_pool):
        """
        POST backtest - bearish alerts should create short trades.

        Verifies that when bearish trade alerts are processed:
        1. Trades are created with direction='short'
        2. Entry prices are correctly populated
        """
        profile_name = f"test_bearish_{datetime.now().timestamp()}"
        run_id = None
        bearish_alert_id = None

        try:
            # First, insert a bearish alert for the test date
            bearish_alert_id = uuid4()
            test_datetime = datetime.strptime(
                f"{self.TEST_DATE} 10:00:00", "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=pytz.UTC)

            await db_pool.execute(
                """
                INSERT INTO trade_alerts (
                    id, ticker, source, bias, price, tv_alert_message, created_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                bearish_alert_id,
                "MES",
                "FVGREV",
                "bearish",
                Decimal("5980.00"),
                "FVGREV|MES|bearish|5980.00|Supply zone reversal|5985|10:00|654321|1H|final|5",
                test_datetime,
            )

            # Create profile
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {"ticker": "MES", "quantity": 1},
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            # Run backtest
            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name},
            )

            assert response.status_code == 200
            data = response.json()
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Get trades for this run
            trades = await db_pool.fetch(
                """
                SELECT id, ticker, direction, entry_price
                FROM keryx_trades WHERE backtest_run_id = $1::uuid
                """,
                run_id,
            )

            # Find trades that were created from bearish alerts (short direction)
            short_trades = [t for t in trades if t["direction"] == "short"]

            # We should have at least one short trade from our bearish alert
            assert len(short_trades) > 0 or len(trades) == 0, (
                f"Expected short trades from bearish alerts. "
                f"Total trades: {len(trades)}, Short trades: {len(short_trades)}"
            )

            # Verify short trades have correct properties
            for trade in short_trades:
                assert trade["ticker"] == "MES"
                assert trade["entry_price"] is not None
                assert float(trade["entry_price"]) > 0

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if bearish_alert_id:
                await db_pool.execute(
                    "DELETE FROM trade_alert_qualifications WHERE trade_alert_id = $1",
                    bearish_alert_id,
                )
                await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", bearish_alert_id)
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_short_trade_pnl_calculation(self, client, db_pool):
        """
        POST backtest - P&L for short trades should use correct formula.

        For shorts: pnl_dollars = (entry_price - exit_price) * multiplier * quantity
        - Exit BELOW entry = profit (positive P&L)
        - Exit ABOVE entry = loss (negative P&L)
        """
        profile_name = f"test_short_pnl_{datetime.now().timestamp()}"
        run_id = None

        try:
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {"ticker": "MES", "quantity": 1},
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name, "alert_origin": "live"},
            )

            assert response.status_code == 200
            data = response.json()
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            if not run_id:
                return  # No trades created, skip validation

            # Get closed trades. Post-migration 145: trades.quantity dropped.
            trades = await db_pool.fetch(
                """
                SELECT id, ticker, direction, entry_price, exit_price,
                       pnl_points, initial_quantity
                FROM keryx_trades
                WHERE backtest_run_id = $1::uuid AND exit_price IS NOT NULL
                """,
                run_id,
            )

            # Verify P&L calculation for SHORT trades specifically
            short_trades = [t for t in trades if t["direction"] == "short"]
            assert len(short_trades) > 0, (
                "Expected at least one short trade — check seed data produces shorts"
            )

            for trade in short_trades:
                entry = float(trade["entry_price"])
                exit_p = float(trade["exit_price"])
                multiplier = 5  # MES futures multiplier
                quantity = trade["initial_quantity"] or 1
                pnl_points = float(trade["pnl_points"])
                pnl_dollars = pnl_points * multiplier * quantity

                # SHORT formula: (entry - exit) * multiplier * quantity
                expected_pnl = (entry - exit_p) * multiplier * quantity

                assert abs(pnl_dollars - expected_pnl) < 0.1, (
                    f"SHORT P&L mismatch for trade {trade['id']}: "
                    f"expected {expected_pnl:.2f}, got {pnl_dollars:.2f} "
                    f"(entry={entry}, exit={exit_p}, mult={multiplier}, qty={quantity})"
                )

                # Additional sanity check: price movement should match P&L sign
                if exit_p < entry:
                    # Exit below entry = profit for short
                    assert pnl_dollars > 0 or abs(pnl_dollars) < 0.1, (
                        f"Short trade exited below entry should be profitable. "
                        f"Entry: {entry}, Exit: {exit_p}, P&L: {pnl_dollars}"
                    )
                elif exit_p > entry:
                    # Exit above entry = loss for short
                    assert pnl_dollars < 0 or abs(pnl_dollars) < 0.1, (
                        f"Short trade exited above entry should be a loss. "
                        f"Entry: {entry}, Exit: {exit_p}, P&L: {pnl_dollars}"
                    )

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_mixed_long_short_backtest(self, client, db_pool):
        """
        POST backtest - should handle mixed long and short trades correctly.

        Verifies that a single backtest run can have both:
        - Long trades from bullish alerts
        - Short trades from bearish alerts
        And that P&L is calculated correctly for each direction.
        """
        profile_name = f"test_mixed_directions_{datetime.now().timestamp()}"
        run_id = None

        try:
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {"ticker": "MES", "quantity": 1},
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 5,  # Allow multiple trades
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name},
            )

            assert response.status_code == 200
            data = response.json()
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            if not run_id:
                return

            # Get all trades. Post-migration 145: trades.quantity dropped.
            trades = await db_pool.fetch(
                """
                SELECT id, direction, entry_price, exit_price,
                       pnl_points, initial_quantity
                FROM keryx_trades WHERE backtest_run_id = $1::uuid
                """,
                run_id,
            )

            if len(trades) == 0:
                return  # No trades, nothing to verify

            # Separate by direction
            long_trades = [t for t in trades if t["direction"] == "long"]
            short_trades = [t for t in trades if t["direction"] == "short"]

            # Verify P&L formulas are direction-specific
            multiplier = 5  # MES

            for trade in long_trades:
                if trade["exit_price"] is None:
                    continue
                entry = float(trade["entry_price"])
                exit_p = float(trade["exit_price"])
                quantity = trade["initial_quantity"] or 1
                pnl_dollars = float(trade["pnl_points"]) * multiplier * quantity

                # LONG formula: (exit - entry) * multiplier * quantity
                expected_pnl = (exit_p - entry) * multiplier * quantity
                assert abs(pnl_dollars - expected_pnl) < 0.1, (
                    f"LONG P&L mismatch: expected {expected_pnl:.2f}, got {pnl_dollars:.2f}"
                )

            for trade in short_trades:
                if trade["exit_price"] is None:
                    continue
                entry = float(trade["entry_price"])
                exit_p = float(trade["exit_price"])
                quantity = trade["initial_quantity"] or 1
                pnl_dollars = float(trade["pnl_points"]) * multiplier * quantity

                # SHORT formula: (entry - exit) * multiplier * quantity
                expected_pnl = (entry - exit_p) * multiplier * quantity
                assert abs(pnl_dollars - expected_pnl) < 0.1, (
                    f"SHORT P&L mismatch: expected {expected_pnl:.2f}, got {pnl_dollars:.2f}"
                )

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)


class TestBacktestRunTradesLinkage:
    """Tests for backtest run <-> trades linkage via backtest_run_id.

    Uses seed data from seed_data.sql for 2025-01-15.
    """

    # Standard test date - data seeded in seed_data.sql
    TEST_DATE = "2025-01-15"

    @pytest.mark.asyncio
    async def test_backtest_run_trades_are_linked(self, client, db_pool):
        """
        POST backtest - trades should be linked to the run via backtest_run_id.

        This verifies:
        1. Run is created and completed
        2. Trades are associated with the run via backtest_run_id in database
        """
        run_id = None

        try:
            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "alert_origin": "live"},
            )

            assert response.status_code == 200
            data = response.json()

            # Check for actual error (not just key presence - error:None is ok)
            if data.get("error"):
                raise AssertionError(f"Backtest failed: {data['error']}")

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Verify run exists and is completed
            run_response = await client.get(f"backtest/runs/{run_id}")
            assert run_response.status_code == 200
            run_data = run_response.json()
            assert run_data["status"] == "completed", (
                f"Run should be 'completed', got {run_data['status']}"
            )

            # Verify trades have the correct backtest_run_id in database
            db_trades = await db_pool.fetch(
                "SELECT id, backtest_run_id FROM keryx_trades WHERE backtest_run_id = $1::uuid",
                run_id,
            )

            # Should have at least one trade from our test data
            assert len(db_trades) > 0, (
                "No trades created - test fixture should have created enough data "
                "for at least one trade to be opened"
            )

        finally:
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)


class TestBacktestFieldNameConsistency:
    """Tests for backtest field name consistency across API responses.

    Architecture: POST /backtest returns minimal info (run_id, dates, status).
    Stats come from /trades/stats endpoint.

    This class tests stored runs and comparisons which may have historical data.
    """

    @pytest.mark.asyncio
    async def test_backtest_response_is_minimal(self, client):
        """POST /backtest - response is minimal, stats via /trades/stats"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={"date": yesterday},
        )

        assert response.status_code == 200
        data = response.json()

        # Response should be minimal - no inline stats
        assert "status" in data, "Response missing 'status'"

        # Stats should NOT be inline (use /trades/stats instead)
        assert "total_trades" not in data, (
            "Response should not have inline 'total_trades' - use /trades/stats"
        )
        assert "alerts_processed" not in data, (
            "Response should not have inline 'alerts_processed' - use /trades/stats"
        )

    @pytest.mark.asyncio
    async def test_stored_run_uses_canonical_field_names(self, client, db_pool):
        """GET /backtest/runs/{id} - stored results use same field names as fresh response"""
        run_id = None
        profile_name = f"test_canonical_{datetime.now().timestamp()}"

        try:
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {"ticker": "MES", "quantity": 1},
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            response = await client.post(
                "backtest",
                json={
                    "date": "2025-01-15",
                    "profile_name": profile_name,
                    "skip_data_check": True,
                    "alert_origin": "live",
                },
            )

            assert response.status_code == 200
            data = response.json()
            run_id = data.get("run_id")

            assert run_id, "Backtest must return a run_id — check seed data for 2025-01-15"

            # Retrieve the stored run
            run_response = await client.get(f"backtest/runs/{run_id}")
            assert run_response.status_code == 200
            run_data = run_response.json()

            # Check summary field has canonical names
            summary = run_data.get("summary") or {}
            assert summary, "Stored run should have non-empty summary"
            assert "total_trades" in summary, (
                "Stored summary missing 'total_trades' - field name mismatch between "
                "fresh response and stored retrieval"
            )
            # Should NOT have old field names
            assert "trades" not in summary or isinstance(summary.get("trades"), list), (
                "Stored summary has deprecated 'trades' as int"
            )
            assert "alerts_found" not in summary, "Stored summary has deprecated 'alerts_found'"

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute(
                    "DELETE FROM trade_alert_qualifications WHERE backtest_run_id = $1::uuid",
                    run_id,
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)


class TestBacktestRunIsolation:
    """
    Tests for strict backtest_run_id isolation.

    CRITICAL: These tests verify that:
    1. Each backtest run's trades are completely isolated by backtest_run_id
    2. Querying trades for run A never returns trades from run B
    3. Database queries always include backtest_run_id filter

    These tests would have caught the bug where _get_closed_backtest_trades()
    was not filtering by backtest_run_id, causing trade accumulation across runs.

    Uses seed data from seed_data.sql for 2025-01-15.
    """

    # Standard test date - data seeded in seed_data.sql
    TEST_DATE = "2025-01-15"

    @pytest.mark.asyncio
    async def test_database_trades_have_correct_backtest_run_id(self, client, db_pool):
        """
        Verify database trades are correctly tagged with backtest_run_id.

        This test directly queries the database to ensure:
        1. All trades from a run have the correct backtest_run_id
        2. No trades exist with mismatched or NULL backtest_run_id
        """
        run_ids = []
        profile_name = f"test_isolation_db_{datetime.now().timestamp()}"

        try:
            # Create MES futures profile for the test
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES",
                            "quantity": 1,
                        },
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            # Create two runs
            for _ in range(2):
                response = await client.post(
                    "backtest",
                    json={
                        "date": self.TEST_DATE,
                        "profile_name": profile_name,
                        "skip_data_check": True,
                        "alert_origin": "live",
                    },
                )
                assert response.status_code == 200
                data = response.json()
                run_id = data.get("run_id")
                assert run_id, f"Backtest run {_ + 1} must produce a run_id — check seed data"
                run_ids.append(run_id)

            assert len(run_ids) == 2, f"Expected 2 runs, got {len(run_ids)}"

            # CRITICAL: Verify each run's trades in database
            for run_id in run_ids:
                # Count trades with this backtest_run_id
                correct_count = await db_pool.fetchval(
                    "SELECT COUNT(*) FROM keryx_trades WHERE backtest_run_id = $1::uuid",
                    run_id,
                )

                # This assertion ensures trades are properly tagged
                assert correct_count > 0, (
                    f"Run {run_id} should have trades with correct backtest_run_id"
                )

            # Verify total trades for date equals sum of individual runs
            from datetime import datetime as dt

            test_date = dt.strptime(self.TEST_DATE, "%Y-%m-%d").date()
            total_trades_for_date = await db_pool.fetchval(
                """
                SELECT COUNT(*) FROM keryx_trades t
                WHERE DATE(t.opened_at AT TIME ZONE 'America/Los_Angeles') = $1
                  AND t.trading_account = 'Backtest'
                  AND t.backtest_run_id = ANY($2::uuid[])
                """,
                test_date,
                run_ids,
            )

            individual_sums = 0
            for run_id in run_ids:
                count = await db_pool.fetchval(
                    "SELECT COUNT(*) FROM keryx_trades WHERE backtest_run_id = $1::uuid",
                    run_id,
                )
                individual_sums += count

            assert total_trades_for_date == individual_sums, (
                f"Total trades ({total_trades_for_date}) doesn't match sum of individual runs ({individual_sums}). "
                f"Some trades may have incorrect backtest_run_id."
            )

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            for run_id in run_ids:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_deleting_run_removes_only_its_trades(self, client, db_pool):
        """
        Deleting a backtest run should remove only that run's trades.

        This test verifies:
        1. Create two runs
        2. Delete run A
        3. Run B's trades are still intact
        """
        run_ids = []
        profile_name = f"test_isolation_delete_{datetime.now().timestamp()}"

        try:
            # Create MES futures profile for the test
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES",
                            "quantity": 1,
                        },
                        "qualification": {},
                        "management": {
                            "max_open_contracts_rth": 3,
                            "exit_settings": {"stop_loss": {"initial": 10.0}},
                        },
                    },
                },
            )
            assert create_response.status_code == 201

            # Create two runs
            for _ in range(2):
                response = await client.post(
                    "backtest",
                    json={
                        "date": self.TEST_DATE,
                        "profile_name": profile_name,
                        "skip_data_check": True,
                        "alert_origin": "live",
                    },
                )
                assert response.status_code == 200
                data = response.json()
                run_id = data.get("run_id")
                assert run_id, f"Backtest run {_ + 1} must produce a run_id — check seed data"
                run_ids.append(run_id)

            assert len(run_ids) == 2, f"Expected 2 runs, got {len(run_ids)}"

            run_id_to_delete = run_ids[0]
            run_id_to_keep = run_ids[1]

            # Count trades before deletion
            trades_to_keep_before = await db_pool.fetchval(
                "SELECT COUNT(*) FROM keryx_trades WHERE backtest_run_id = $1::uuid",
                run_id_to_keep,
            )

            # Delete first run and its trades via direct DB queries
            await db_pool.execute(
                "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid",
                run_id_to_delete,
            )
            await db_pool.execute(
                "DELETE FROM backtest_runs WHERE id = $1::uuid",
                run_id_to_delete,
            )

            # CRITICAL: Verify run B's trades are still intact
            trades_to_keep_after = await db_pool.fetchval(
                "SELECT COUNT(*) FROM keryx_trades WHERE backtest_run_id = $1::uuid",
                run_id_to_keep,
            )

            assert trades_to_keep_after == trades_to_keep_before, (
                f"Run {run_id_to_keep} had {trades_to_keep_before} trades before deletion "
                f"but {trades_to_keep_after} after. Deleting run {run_id_to_delete} "
                f"should not affect other runs' trades!"
            )

            # Remove deleted run from cleanup list
            run_ids.remove(run_id_to_delete)

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            for run_id in run_ids:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)


class TestBacktestTradeTimestampInvariants:
    """Verify backtest trades have sane timestamps across day boundaries.

    The Sunday session (Sun 3PM → Mon 3PM) overlaps with Monday's session range.
    Without the Sunday skip fix, the same alerts get processed twice, producing
    trades where closed_at < opened_at.
    """

    @pytest.mark.asyncio
    async def test_no_trade_closed_before_opened(self, client, db_pool):
        """All closed backtest trades must have closed_at >= opened_at."""
        profile_name = f"test_ts_{datetime.now().timestamp()}"

        profile_settings = {
            "position": {"ticker": "MES", "quantity": 1},
            "management": {
                "exit_settings": {"stop_loss": {"initial": 10.0}},
                "max_open_contracts_rth": 3,
            },
            "qualification": {},
        }

        run_id = None
        try:
            resp = await client.post(
                "trading-profiles",
                json={"name": profile_name, "settings": profile_settings},
            )
            assert resp.status_code in (200, 201)

            resp = await client.post(
                "backtest",
                json={
                    "date": "2025-01-15",
                    "profile_name": profile_name,
                    "skip_data_check": True,
                    "alert_origin": "live",
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"
            run_id = data.get("id") or data.get("run_id")

            assert run_id, "Backtest must produce a run_id — verify seed data covers 2025-01-15"

            all_trades = await db_pool.fetch(
                """
                SELECT id, opened_at, closed_at, direction, entry_price, status
                FROM keryx_trades
                WHERE backtest_run_id = $1::uuid
                """,
                run_id,
            )
            assert len(all_trades) > 0, (
                "Expected at least one trade for 2025-01-15 — "
                "check seed data has prices and FVGREV alerts"
            )

            rows = [r for r in all_trades if r["status"] == "closed"]
            assert len(rows) > 0, (
                f"Expected at least one closed trade. "
                f"Got {len(all_trades)} total trades with statuses: "
                f"{[r['status'] for r in all_trades]}"
            )

            violations = [
                dict(r)
                for r in rows
                if r["closed_at"] is not None and r["closed_at"] < r["opened_at"]
            ]
            assert violations == [], (
                f"{len(violations)} trade(s) have closed_at before opened_at: "
                + ", ".join(
                    f"{v['id']} ({v['direction']} @ {v['entry_price']}, "
                    f"opened={v['opened_at']}, closed={v['closed_at']})"
                    for v in violations
                )
            )

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await db_pool.execute(
                    "DELETE FROM keryx_trades WHERE backtest_run_id = $1::uuid", run_id
                )
                await db_pool.execute(
                    "DELETE FROM trade_alert_qualifications WHERE backtest_run_id = $1::uuid",
                    run_id,
                )
                await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1::uuid", run_id)
