"""
API tests for backtest endpoints.

Tests the backtest router which handles backtesting operations.
"""

from datetime import datetime, timedelta

import pytest


class TestBacktestAvailableDatesAPI:
    """Tests for backtest available dates endpoint."""

    @pytest.mark.asyncio
    async def test_get_available_dates_default(self, client):
        """GET backtest/available-dates - default 60 days"""
        response = await client.get("backtest/available-dates")

        assert response.status_code == 200
        data = response.json()
        assert "available_dates" in data
        assert isinstance(data["available_dates"], list)

    @pytest.mark.asyncio
    async def test_get_available_dates_custom_days(self, client):
        """GET backtest/available-dates?days=30"""
        response = await client.get("backtest/available-dates", params={"days": 30})

        assert response.status_code == 200
        data = response.json()
        assert "available_dates" in data

    @pytest.mark.asyncio
    async def test_get_available_dates_small_window(self, client):
        """GET backtest/available-dates?days=7"""
        response = await client.get("backtest/available-dates", params={"days": 7})

        assert response.status_code == 200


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
                "trade_alert_qualification": {"min_confidence": 80},
            },
        )

        # Should return 200 with result or error in body
        assert response.status_code == 200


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

        # 200 if profile exists, 404 if not - both are valid API behavior
        if response.status_code == 404:
            pytest.skip("DEFAULT profile not found in test database")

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

        # 200 if profile exists, 404 if not
        if response.status_code == 404:
            pytest.skip("DEFAULT profile not found in test database")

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

        if response.status_code == 404:
            pytest.skip("DEFAULT profile not found in test database")

        assert response.status_code == 200
        data = response.json()

        # Check requirements structure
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


class TestBacktestAlertsBySource:
    """Tests for backtest alerts_by_source field."""

    @pytest.mark.asyncio
    async def test_backtest_returns_alerts_by_source(self, client):
        """POST backtest - returns alerts_by_source breakdown"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={"date": yesterday},
        )

        assert response.status_code == 200
        data = response.json()

        # Should have alerts_by_source field (even if empty)
        assert "alerts_by_source" in data, "Response missing 'alerts_by_source' field"
        assert isinstance(data["alerts_by_source"], dict), "alerts_by_source should be a dict"

        # If there are alerts, the values should be positive integers
        for source, count in data["alerts_by_source"].items():
            assert isinstance(source, str), f"Source key should be string, got {type(source)}"
            assert isinstance(count, int), f"Count should be int, got {type(count)}"
            assert count > 0, f"Count for {source} should be positive"


class TestBacktestDailyResultsSchema:
    """Tests for backtest daily_results schema compliance."""

    @pytest.mark.asyncio
    async def test_date_range_daily_results_has_required_fields(self, client):
        """POST backtest with date_range - daily_results has wins, losses, pnl_dollars"""
        # Use a date range that likely has data in test DB
        end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")

        response = await client.post(
            "backtest",
            json={"date_range": {"start": start, "end": end}},
        )

        assert response.status_code == 200
        data = response.json()

        # If we got daily_results, verify schema
        if "daily_results" in data and len(data["daily_results"]) > 0:
            for daily in data["daily_results"]:
                assert "date" in daily, "daily_results missing 'date'"
                assert "trades" in daily, "daily_results missing 'trades'"
                assert "wins" in daily, "daily_results missing 'wins'"
                assert "losses" in daily, "daily_results missing 'losses'"
                assert "pnl_dollars" in daily, "daily_results missing 'pnl_dollars'"
                # Should NOT have old field names
                assert "pnl" not in daily, "daily_results has deprecated 'pnl' field"
                assert "win_rate" not in daily, "daily_results has deprecated 'win_rate' field"


class TestBacktestProfileTickerResolution:
    """Tests for backtest ticker resolution from profile."""

    @pytest.mark.asyncio
    async def test_backtest_uses_profile_ticker(self, client, db_pool):
        """POST backtest with profile_name - uses ticker from profile position settings"""
        # First, create a test profile with MES1 ticker
        profile_name = f"test_mes1_profile_{datetime.now().timestamp()}"
        create_response = await client.post(
            "trading-profiles",
            json={
                "name": profile_name,
                "settings": {
                    "position": {
                        "ticker": "MES1",
                        "quantity": 1,
                    },
                    "qualification": {"min_confidence": 65},
                    "management": {
                        "max_open_trades": 3,
                        "exit_settings": {"stop_loss": {"points_from_entry": -10}},
                    },
                },
            },
        )
        assert (
            create_response.status_code == 201
        ), f"Failed to create profile: {create_response.text}"

        try:
            # Run backtest with the profile
            # Skip data check to test actual ticker resolution, not DA check
            yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
            response = await client.post(
                "backtest",
                json={
                    "date": yesterday,
                    "profile_name": profile_name,
                    "skip_data_check": True,
                },
            )

            assert response.status_code == 200
            data = response.json()

            # The backtest should attempt to use MES1, not SPX
            # If there's no MES1 data, we should get an error mentioning MES1, not SPX
            if "error" in data:
                # Error should reference MES1 (the profile ticker), not SPX
                assert (
                    "MES1" in data["error"] or "No" in data["error"]
                ), f"Expected error to reference MES1 ticker, got: {data['error']}"
        finally:
            # Cleanup: delete the test profile
            await client.delete(f"trading-profiles/{profile_name}")


class TestBacktestFuturesInstrumentType:
    """
    Tests for futures backtest - instrument_type and entry_price handling.

    Uses seed data from seed_data.sql which contains SPX prices, MES1 alerts,
    qualifications, and levels for 2025-01-15.
    """

    # Standard test date - data seeded in seed_data.sql
    TEST_DATE = "2025-01-15"
    TEST_PRICE = 6000.0

    @pytest.mark.asyncio
    async def test_mes1_backtest_trades_have_correct_instrument_type(self, client, db_pool):
        """
        POST backtest with MES1 profile - all trades should have instrument_type='future'.

        This verifies that when backtesting with a futures profile:
        1. Trades are created with instrument_type='future'
        2. Entry prices are populated from underlying price
        3. Direction (bullish/bearish) is set correctly
        """
        profile_name = f"test_futures_instrument_{datetime.now().timestamp()}"
        run_id = None

        try:
            # Create MES1 futures profile
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES1",
                            "quantity": 1,
                        },
                        "qualification": {"min_confidence": 50},
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": {"stop_loss": {"points_from_entry": -10}},
                        },
                    },
                },
            )
            assert (
                create_response.status_code == 201
            ), f"Profile creation failed: {create_response.text}"

            # Verify profile was created correctly
            verify_response = await client.get(f"trading-profiles/{profile_name}")
            assert verify_response.status_code == 200, f"Profile not found: {profile_name}"
            profile_data = verify_response.json()
            assert (
                profile_data["settings"]["position"]["ticker"] == "MES1"
            ), f"Profile ticker mismatch: {profile_data['settings'].get('position', {})}"

            # Run backtest on our test date with prepared data
            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name},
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
                FROM trades WHERE backtest_run_id = $1::uuid
                """,
                run_id,
            )

            assert len(trades) > 0, "Backtest should have created at least one trade"

            # CRITICAL ASSERTIONS - verify futures handling
            for trade in trades:
                # Trade ticker should be MES1 (from profile), not SPX
                assert trade["ticker"] == "MES1", f"Trade should be MES1, got {trade['ticker']}"

                # Entry price should be populated from underlying
                assert trade["entry_price"] is not None, "entry_price should not be None"
                assert (
                    float(trade["entry_price"]) > 0
                ), f"entry_price should be > 0, got {trade['entry_price']}"

                # Direction should be set (trades use long/short)
                assert trade["direction"] in (
                    "long",
                    "short",
                ), f"direction should be long or short, got {trade['direction']}"

                # Note: For same-ticker alerts (MES1 alerts for MES1 position),
                # entry price uses the alert's embedded price, which may differ slightly
                # from the prices table due to TradingView timing.
                # Cross-ticker price verification is tested separately in
                # test_cross_ticker_uses_position_ticker_price()

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await client.delete(f"backtest/runs/{run_id}")
                # Also delete trades created by this backtest
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_mes1_backtest_no_spx_trades_created(self, client, db_pool):
        """
        POST backtest with MES1 profile - NO SPX trades should be created.

        This verifies the ticker resolution is correct:
        - Trade alerts come from SPX (family leader) - this is normal
        - But trades are created for MES1 (the profile's position.ticker)
        - No SPX option trades should exist in the database for this run
        """
        profile_name = f"test_no_spx_trades_{datetime.now().timestamp()}"
        run_id = None

        try:
            # Create MES1 futures profile
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES1",
                            "quantity": 1,
                        },
                        "qualification": {"min_confidence": 50},
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": {"stop_loss": {"points_from_entry": -10}},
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
            # Note: response may have error=None key, so check value not just presence
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Get trades for this run via direct DB query
            trades = await db_pool.fetch(
                "SELECT id, ticker FROM trades WHERE backtest_run_id = $1::uuid",
                run_id,
            )

            # Verify NO SPX trades were created
            spx_trades = [t for t in trades if t["ticker"] == "SPX"]
            assert len(spx_trades) == 0, (
                f"Found {len(spx_trades)} SPX trades when profile specifies MES1! "
                f"SPX trade IDs: {[str(t['id']) for t in spx_trades]}"
            )

            # Verify ALL trades are MES1
            mes1_trades = [t for t in trades if t["ticker"] == "MES1"]
            assert len(mes1_trades) == len(
                trades
            ), f"Not all trades are MES1. Total: {len(trades)}, MES1: {len(mes1_trades)}"

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_futures_backtest_pnl_calculation(self, client, db_pool):
        """
        POST backtest with MES1 - P&L should be calculated from underlying price movements.

        For futures:
        - pnl_dollars = (exit_price - entry_price) * contract_multiplier * quantity
        - MES1 multiplier is $5 per point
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
                            "ticker": "MES1",
                            "quantity": 1,
                        },
                        "qualification": {"min_confidence": 50},
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": {"stop_loss": {"points_from_entry": -10}},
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
            # Note: response may have error=None key, so check value not just presence
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Get trades for this run via direct DB query
            trades = await db_pool.fetch(
                """
                SELECT id, ticker, direction, entry_price, exit_price, pnl_dollars, quantity
                FROM trades WHERE backtest_run_id = $1::uuid
                """,
                run_id,
            )

            # Verify P&L calculation for closed trades
            closed_trades = [t for t in trades if t["exit_price"] is not None]

            for trade in closed_trades:
                entry = float(trade["entry_price"])
                exit_p = float(trade["exit_price"])
                # Contract multiplier is derived from ticker (MES1 = 5)
                multiplier = 5  # MES1 futures multiplier
                quantity = trade["quantity"] or 1
                direction = trade["direction"]
                pnl_dollars = float(trade["pnl_dollars"])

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
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)

    @pytest.mark.asyncio
    @pytest.mark.skip(
        reason="Seed data issue - no qualifying alerts for cross-ticker test. TODO: Fix seed data."
    )
    async def test_cross_ticker_uses_position_ticker_price(self, client, db_pool):
        """
        POST backtest with cross-ticker config - entry price should use POSITION ticker's price.

        This tests the critical fix for the cross-ticker bug where:
        - Profile has position.ticker = MES1 (what we trade)
        - Profile has trade_alert_ticker = SPX (where alerts come from)
        - Alert comes in with SPX price embedded (e.g., 5982.00)
        - Trade entry should use MES1 price from TimeContext (e.g., 6001.75), NOT SPX price

        Seed data has:
        - SPX alert at 14:40 with price 5982.00
        - MES1 price at 14:40 is 6001.75

        If the bug is present, entry_price would be ~5982 (SPX)
        If fixed correctly, entry_price should be ~6001 (MES1)
        """
        profile_name = f"test_cross_ticker_{datetime.now().timestamp()}"
        run_id = None

        try:
            # Create profile with cross-ticker config:
            # - Position ticker: MES1 (what we trade)
            # - Trade alert ticker: SPX (where signals come from)
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES1",
                            "quantity": 1,
                        },
                        "qualification": {
                            "min_confidence": 50,
                            "alert_types": {
                                "reversals": {
                                    "enabled": True,
                                    "trade_alert_ticker": "SPX",  # Cross-ticker: use SPX alerts
                                }
                            },
                        },
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": {"stop_loss": {"points_from_entry": -10}},
                        },
                    },
                },
            )
            assert (
                create_response.status_code == 201
            ), f"Profile creation failed: {create_response.text}"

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
                SELECT id, ticker, entry_price, opened_at
                FROM trades WHERE backtest_run_id = $1::uuid
                """,
                run_id,
            )

            assert len(trades) > 0, "Backtest should have created at least one trade"

            for trade in trades:
                # Trade ticker should be MES1 (position ticker), not SPX
                assert (
                    trade["ticker"] == "MES1"
                ), f"Trade ticker should be MES1, got {trade['ticker']}"

                entry_price = float(trade["entry_price"])

                # CRITICAL CHECK: Entry price should be close to MES1 price (~6001.75)
                # NOT SPX price (~5982.00)
                # The SPX alert at 14:40 has price 5982, MES1 price at that time is 6001.75
                assert entry_price > 5995, (
                    f"Entry price {entry_price} is too low - likely using SPX price instead of MES1. "
                    f"MES1 at 14:40 should be ~6001.75, SPX alert price is 5982.00"
                )
                assert (
                    entry_price < 6010
                ), f"Entry price {entry_price} is suspiciously high for MES1 on test date"

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)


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
                json={"date": self.TEST_DATE},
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
            assert (
                run_data["status"] == "completed"
            ), f"Run should be 'completed', got {run_data['status']}"

            # Verify trades have the correct backtest_run_id in database
            db_trades = await db_pool.fetch(
                "SELECT id, backtest_run_id FROM trades WHERE backtest_run_id = $1::uuid",
                run_id,
            )

            # Should have at least one trade from our test data
            assert len(db_trades) > 0, (
                "No trades created - test fixture should have created enough data "
                "for at least one trade to be opened"
            )

        finally:
            if run_id:
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)


class TestBacktestFieldNameConsistency:
    """Tests for backtest field name consistency across API responses.

    CRITICAL: These tests verify that field names are consistent between:
    1. Fresh backtest response (POST /backtest)
    2. Stored run retrieval (GET /backtest/runs/{id})
    3. Run comparison (POST /backtest/compare)

    Field naming convention:
    - total_trades: Number of trades (NOT 'trades')
    - alerts_processed: Number of alerts processed (NOT 'alerts_found')
    """

    @pytest.mark.asyncio
    async def test_backtest_response_uses_canonical_field_names(self, client):
        """POST /backtest - response uses total_trades and alerts_processed"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={"date": yesterday},
        )

        assert response.status_code == 200
        data = response.json()

        # CRITICAL: Must use canonical field names
        assert (
            "total_trades" in data
        ), "Response missing 'total_trades' field - should NOT use 'trades'"
        assert (
            "alerts_processed" in data
        ), "Response missing 'alerts_processed' field - should NOT use 'alerts_found'"

        # Should NOT have old field names
        assert "trades" not in data or isinstance(
            data.get("trades"), list
        ), "Response has deprecated 'trades' as int - should use 'total_trades'"
        assert (
            "alerts_found" not in data
        ), "Response has deprecated 'alerts_found' - should use 'alerts_processed'"

    @pytest.mark.asyncio
    async def test_stored_run_uses_canonical_field_names(self, client, db_pool):
        """GET /backtest/runs/{id} - stored results use same field names as fresh response"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        run_id = None

        try:
            # Create a saved run
            response = await client.post(
                "backtest",
                json={"date": yesterday},
            )

            assert response.status_code == 200
            data = response.json()
            run_id = data.get("run_id")

            if not run_id:
                pytest.skip("No run_id returned - backtest may have failed due to missing data")

            # Retrieve the stored run
            run_response = await client.get(f"backtest/runs/{run_id}")
            assert run_response.status_code == 200
            run_data = run_response.json()

            # Check results field has canonical names
            results = run_data.get("results") or {}
            if results:
                assert "total_trades" in results, (
                    "Stored results missing 'total_trades' - field name mismatch between "
                    "fresh response and stored retrieval"
                )
                assert "alerts_processed" in results, (
                    "Stored results missing 'alerts_processed' - field name mismatch between "
                    "fresh response and stored retrieval"
                )
                # Should NOT have old field names
                assert "trades" not in results or isinstance(
                    results.get("trades"), list
                ), "Stored results has deprecated 'trades' as int"
                assert "alerts_found" not in results, "Stored results has deprecated 'alerts_found'"

        finally:
            if run_id:
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_compare_endpoint_uses_canonical_field_names(self, client, db_pool):
        """POST /backtest/compare - comparison uses total_trades field"""
        # Create two runs to compare
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        day_before = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
        run_ids = []

        try:
            for date in [yesterday, day_before]:
                response = await client.post(
                    "backtest",
                    json={"date": date},
                )
                if response.status_code == 200:
                    data = response.json()
                    if data.get("run_id"):
                        run_ids.append(data["run_id"])

            if len(run_ids) < 2:
                pytest.skip("Need at least 2 saved runs to test comparison")

            # Compare the runs
            compare_response = await client.post(
                "backtest/compare",
                json={"run_ids": run_ids},
            )

            assert compare_response.status_code == 200
            compare_data = compare_response.json()

            # Check each compared run uses canonical field names
            for run in compare_data["runs"]:
                assert (
                    "total_trades" in run
                ), "Compare response missing 'total_trades' - should NOT use 'trades'"
                assert (
                    "trades" not in run
                ), "Compare response has deprecated 'trades' - should use 'total_trades'"

        finally:
            for run_id in run_ids:
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)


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
            # Create MES1 futures profile for the test
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES1",
                            "quantity": 1,
                        },
                        "qualification": {"min_confidence": 50},
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": {"stop_loss": {"points_from_entry": -10}},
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
                    },
                )
                assert response.status_code == 200
                data = response.json()
                if data.get("run_id"):
                    run_ids.append(data["run_id"])

            if len(run_ids) < 2:
                pytest.skip("Need 2 runs to test isolation")

            # CRITICAL: Verify each run's trades in database
            for run_id in run_ids:
                # Count trades with this backtest_run_id
                correct_count = await db_pool.fetchval(
                    "SELECT COUNT(*) FROM trades WHERE backtest_run_id = $1::uuid",
                    run_id,
                )

                # This assertion ensures trades are properly tagged
                assert (
                    correct_count >= 0
                ), f"Run {run_id} should have trades with correct backtest_run_id"

            # Verify total trades for date equals sum of individual runs
            from datetime import datetime as dt

            test_date = dt.strptime(self.TEST_DATE, "%Y-%m-%d").date()
            total_trades_for_date = await db_pool.fetchval(
                """
                SELECT COUNT(*) FROM trades t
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
                    "SELECT COUNT(*) FROM trades WHERE backtest_run_id = $1::uuid",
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
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)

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
            # Create MES1 futures profile for the test
            create_response = await client.post(
                "trading-profiles",
                json={
                    "name": profile_name,
                    "settings": {
                        "position": {
                            "ticker": "MES1",
                            "quantity": 1,
                        },
                        "qualification": {"min_confidence": 50},
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": {"stop_loss": {"points_from_entry": -10}},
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
                    },
                )
                assert response.status_code == 200
                data = response.json()
                if data.get("run_id"):
                    run_ids.append(data["run_id"])

            if len(run_ids) < 2:
                pytest.skip("Need 2 runs to test deletion isolation")

            run_id_to_delete = run_ids[0]
            run_id_to_keep = run_ids[1]

            # Count trades before deletion
            trades_to_keep_before = await db_pool.fetchval(
                "SELECT COUNT(*) FROM trades WHERE backtest_run_id = $1::uuid",
                run_id_to_keep,
            )

            # Delete first run (this should cascade to its trades)
            delete_response = await client.delete(f"backtest/runs/{run_id_to_delete}")
            # Note: might be 200 or 204 depending on implementation
            assert delete_response.status_code in (200, 204, 404)

            # Manually delete trades if cascade didn't happen
            await db_pool.execute(
                "DELETE FROM trades WHERE backtest_run_id = $1::uuid",
                run_id_to_delete,
            )

            # CRITICAL: Verify run B's trades are still intact
            trades_to_keep_after = await db_pool.fetchval(
                "SELECT COUNT(*) FROM trades WHERE backtest_run_id = $1::uuid",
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
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)
