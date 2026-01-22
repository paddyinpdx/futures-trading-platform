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
            json={"date": yesterday, "save_run": False},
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
            json={"date_range": {"start": start, "end": end}, "save_run": False},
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
                        "instrument_type": "future",
                        "quantity": 1,
                    },
                    "qualification": {"min_confidence": 65},
                    "management": {"stop_loss_pct": 30},
                },
            },
        )
        assert (
            create_response.status_code == 201
        ), f"Failed to create profile: {create_response.text}"

        try:
            # Run backtest with the profile (don't save to avoid polluting DB)
            # Skip data check to test actual ticker resolution, not DA check
            yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
            response = await client.post(
                "backtest",
                json={
                    "date": yesterday,
                    "profile_name": profile_name,
                    "save_run": False,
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

    These tests create all necessary data (trade alerts, prices, levels) to ensure
    backtests can run without relying on existing data in the test database.
    """

    # Test date - far in the past to avoid conflicts with seed data
    TEST_DATE = "2025-01-15"
    TEST_PRICE = 6000.0

    @pytest.fixture
    async def backtest_data(self, db_pool):
        """
        Set up all data needed for a backtest to run.

        Creates:
        - SPX trade alerts (signals come from family leader)
        - SPX underlying prices (for backtester price lookups)
        - SPX levels (for qualification context)

        Cleanup happens automatically after test.

        CRITICAL:
        - Prices must use source='SCHWAB' (backtester filters by SCHWAB/THETADATA)
        - Timestamps must be UTC with timezone info
        """
        created_ids = {"alerts": [], "confidences": [], "prices": [], "levels": []}
        from uuid import uuid4
        from decimal import Decimal
        from datetime import datetime as dt, timezone

        # Create underlying prices for the backtest date (5-minute intervals)
        # Times are in UTC - 14:30 UTC = 6:30 AM PT (market open)
        # Prices: rally from 6000 -> 6020 with small pullback in middle
        price_sequence = [
            (6000.0, "14:30:00"),  # Market open
            (6005.0, "14:35:00"),
            (6010.0, "14:40:00"),  # Rally
            (6015.0, "14:45:00"),  # Peak
            (6012.0, "14:50:00"),  # Small pullback
            (6008.0, "14:55:00"),
            (6010.0, "15:00:00"),
            (6012.0, "15:05:00"),
            (6015.0, "15:10:00"),
            (6018.0, "15:15:00"),
            (6020.0, "15:20:00"),
        ]

        for price, time_str in price_sequence:
            # Create timezone-aware UTC timestamp
            ts = dt.strptime(f"{self.TEST_DATE} {time_str}", "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
            await db_pool.execute(
                """
                INSERT INTO prices (created_at, ticker, price, source)
                VALUES ($1, $2, $3, $4)
                """,
                ts,
                "SPX",
                Decimal(str(price)),
                "SCHWAB",  # CRITICAL: backtester filters by SCHWAB/THETADATA
            )

        # Create a bullish trade alert during the rally
        # IMPORTANT: Alert ticker must match position.ticker (MES1), not SPX
        # Prices come from SPX (family leader), but alerts come from position ticker
        alert_id = uuid4()
        alert_ts = dt.strptime(f"{self.TEST_DATE} 14:40:00", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            alert_id,
            alert_ts,
            "MES1",  # Must match position.ticker
            "REV",
            "bullish",
            Decimal("6010.0"),
            "REV|MES1|bullish|Test Pinbar (80%)|6010.0",
        )
        created_ids["alerts"].append(alert_id)

        # Create confidence record for the alert
        confidence_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            80,
            80,
            '{"tags": [], "action": "trade", "skip_reason": null}',
        )
        created_ids["confidences"].append(confidence_id)

        # Create supporting levels for the test date
        level_ts = dt.strptime(f"{self.TEST_DATE} 14:30:00", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        level_result = await db_pool.fetchval(
            """
            INSERT INTO levels (created_at, ticker, name, display_name, price, source, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING id
            """,
            level_ts,
            "SPX",
            "5m8EMA",
            "5m 8 EMA",
            Decimal("6008.0"),  # EMA just below price - supportive for bullish
            "MA",
            "MA|SPX|5m8EMA|6008.0",
        )
        created_ids["levels"].append(level_result)

        yield created_ids

        # Cleanup - MUST delete in correct order due to FK constraints:
        # 1. First delete any trades that reference our confidences
        # 2. Then delete confidences
        # 3. Then delete alerts
        # 4. Then delete prices/levels

        if created_ids["alerts"]:
            # Get confidence IDs for our alerts
            confidence_ids = await db_pool.fetch(
                "SELECT id FROM trade_alert_qualifications WHERE trade_alert_id = ANY($1::uuid[])",
                created_ids["alerts"],
            )
            conf_id_list = [r["id"] for r in confidence_ids]

            # Delete trades that reference our confidences (created by backtest)
            if conf_id_list:
                await db_pool.execute(
                    "DELETE FROM trades WHERE trade_alert_qualification_id = ANY($1::uuid[])",
                    conf_id_list,
                )

            # Now delete confidences
            await db_pool.execute(
                "DELETE FROM trade_alert_qualifications WHERE trade_alert_id = ANY($1::uuid[])",
                created_ids["alerts"],
            )
            # Delete alerts
            await db_pool.execute(
                "DELETE FROM trade_alerts WHERE id = ANY($1::uuid[])",
                created_ids["alerts"],
            )

        # Delete prices by date (UTC timestamps)
        test_dt_start = dt.strptime(f"{self.TEST_DATE} 00:00:00", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        test_dt_end = dt.strptime(f"{self.TEST_DATE} 23:59:59", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        await db_pool.execute(
            "DELETE FROM prices WHERE ticker = 'SPX' AND created_at BETWEEN $1 AND $2",
            test_dt_start,
            test_dt_end,
        )
        if created_ids["levels"]:
            await db_pool.execute(
                "DELETE FROM levels WHERE id = ANY($1::int[])", created_ids["levels"]
            )

    @pytest.mark.asyncio
    async def test_mes1_backtest_trades_have_correct_instrument_type(
        self, client, db_pool, backtest_data
    ):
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
                            "instrument_type": "future",
                            "quantity": 1,
                        },
                        "qualification": {"min_confidence": 50},
                        "management": {"stop_loss_pct": 30},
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
                json={"date": self.TEST_DATE, "profile_name": profile_name, "save_run": True},
            )

            assert response.status_code == 200
            data = response.json()

            # Should not error - we created the necessary data
            # Note: response may have error=None key, so check value not just presence
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Get trades for this run
            trades_response = await client.get(f"backtest/runs/{run_id}/trades")
            assert trades_response.status_code == 200
            trades_data = trades_response.json()

            assert trades_data["total"] > 0, "Backtest should have created at least one trade"

            # CRITICAL ASSERTIONS - verify futures handling
            for trade in trades_data["trades"]:
                # Trade ticker should be MES1 (from profile), not SPX
                assert trade["ticker"] == "MES1", f"Trade should be MES1, got {trade['ticker']}"

                # Entry price should be populated from underlying
                assert trade["entry_price"] is not None, "entry_price should not be None"
                assert (
                    trade["entry_price"] > 0
                ), f"entry_price should be > 0, got {trade['entry_price']}"

                # Direction should be set (trades use long/short)
                assert trade["direction"] in (
                    "long",
                    "short",
                ), f"direction should be long or short, got {trade['direction']}"

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await client.delete(f"backtest/runs/{run_id}")
                # Also delete trades created by this backtest
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_mes1_backtest_no_spx_trades_created(self, client, db_pool, backtest_data):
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
                            "instrument_type": "future",
                            "quantity": 1,
                        },
                        "qualification": {"min_confidence": 50},
                        "management": {"stop_loss_pct": 30},
                    },
                },
            )
            assert create_response.status_code == 201

            # Run backtest
            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name, "save_run": True},
            )

            assert response.status_code == 200
            data = response.json()
            # Note: response may have error=None key, so check value not just presence
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            # Get trades for this run
            trades_response = await client.get(f"backtest/runs/{run_id}/trades")
            assert trades_response.status_code == 200
            trades_data = trades_response.json()

            # Verify NO SPX trades were created
            spx_trades = [t for t in trades_data["trades"] if t["ticker"] == "SPX"]
            assert len(spx_trades) == 0, (
                f"Found {len(spx_trades)} SPX trades when profile specifies MES1! "
                f"SPX trade IDs: {[t['id'] for t in spx_trades]}"
            )

            # Verify ALL trades are MES1
            mes1_trades = [t for t in trades_data["trades"] if t["ticker"] == "MES1"]
            assert (
                len(mes1_trades) == trades_data["total"]
            ), f"Not all trades are MES1. Total: {trades_data['total']}, MES1: {len(mes1_trades)}"

        finally:
            await client.delete(f"trading-profiles/{profile_name}")
            if run_id:
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)

    @pytest.mark.asyncio
    async def test_futures_backtest_pnl_calculation(self, client, db_pool, backtest_data):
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
                            "instrument_type": "future",
                            "quantity": 1,
                        },
                        "qualification": {"min_confidence": 50},
                        "management": {"stop_loss_pct": 30},
                    },
                },
            )
            assert create_response.status_code == 201

            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "profile_name": profile_name, "save_run": True},
            )

            assert response.status_code == 200
            data = response.json()
            # Note: response may have error=None key, so check value not just presence
            assert not data.get("error"), f"Backtest failed: {data.get('error')}"

            run_id = data.get("run_id")
            assert run_id, "Backtest should have created a run"

            trades_response = await client.get(f"backtest/runs/{run_id}/trades")
            assert trades_response.status_code == 200
            trades_data = trades_response.json()

            # Verify P&L calculation for closed trades
            closed_trades = [t for t in trades_data["trades"] if t["exit_price"] is not None]

            for trade in closed_trades:
                entry = trade["entry_price"]
                exit_p = trade["exit_price"]
                # Contract multiplier is derived from ticker (MES1 = 5)
                multiplier = 5  # MES1 futures multiplier
                quantity = trade.get("quantity", 1)
                direction = trade["direction"]
                pnl_dollars = trade["pnl_dollars"]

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


class TestBacktestRunTradesLinkage:
    """Tests for backtest run <-> trades linkage."""

    TEST_DATE = "2025-01-16"  # Different date to avoid conflicts

    @pytest.fixture
    async def linkage_test_data(self, db_pool):
        """Set up data for linkage test with correct source and timezone."""
        created_ids = {"alerts": [], "prices": [], "levels": []}
        from uuid import uuid4
        from decimal import Decimal
        from datetime import datetime as dt, timezone

        # Create price data with SCHWAB source and UTC timestamps
        price_sequence = [
            (5900.0, "14:30:00"),
            (5905.0, "14:35:00"),
            (5910.0, "14:40:00"),
            (5915.0, "14:45:00"),
            (5920.0, "14:50:00"),
            (5925.0, "14:55:00"),
            (5930.0, "15:00:00"),
        ]

        for price, time_str in price_sequence:
            ts = dt.strptime(f"{self.TEST_DATE} {time_str}", "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
            await db_pool.execute(
                "INSERT INTO prices (created_at, ticker, price, source) VALUES ($1, $2, $3, $4)",
                ts,
                "SPX",
                Decimal(str(price)),
                "SCHWAB",
            )

        # Create trade alert with UTC timestamp
        # IMPORTANT: Alert ticker must match position.ticker used by active profile
        # For these tests we need MES1 alerts since that's what profiles use
        alert_id = uuid4()
        alert_ts = dt.strptime(f"{self.TEST_DATE} 14:40:00", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            alert_id,
            alert_ts,
            "MES1",  # Must match position.ticker
            "REV",
            "bullish",
            Decimal("5910.0"),
            "REV|MES1|bullish|Test (85%)|5910.0",
        )
        created_ids["alerts"].append(alert_id)

        # Create confidence
        confidence_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            85,
            85,
            '{"tags": [], "action": "trade"}',
        )

        yield created_ids

        # Cleanup - MUST delete in correct order due to FK constraints
        if created_ids["alerts"]:
            # Get confidence IDs for our alerts
            confidence_ids = await db_pool.fetch(
                "SELECT id FROM trade_alert_qualifications WHERE trade_alert_id = ANY($1::uuid[])",
                created_ids["alerts"],
            )
            conf_id_list = [r["id"] for r in confidence_ids]

            # Delete trades that reference our confidences (created by backtest)
            if conf_id_list:
                await db_pool.execute(
                    "DELETE FROM trades WHERE trade_alert_qualification_id = ANY($1::uuid[])",
                    conf_id_list,
                )

            # Delete confidences then alerts
            await db_pool.execute(
                "DELETE FROM trade_alert_qualifications WHERE trade_alert_id = ANY($1::uuid[])",
                created_ids["alerts"],
            )
            await db_pool.execute(
                "DELETE FROM trade_alerts WHERE id = ANY($1::uuid[])",
                created_ids["alerts"],
            )

        # Delete prices
        test_dt_start = dt.strptime(f"{self.TEST_DATE} 00:00:00", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        test_dt_end = dt.strptime(f"{self.TEST_DATE} 23:59:59", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        await db_pool.execute(
            "DELETE FROM prices WHERE ticker = 'SPX' AND created_at BETWEEN $1 AND $2",
            test_dt_start,
            test_dt_end,
        )

    @pytest.mark.asyncio
    async def test_backtest_run_trades_are_linked(self, client, db_pool, linkage_test_data):
        """
        POST backtest with save_run=True - trades should be linked to the run via backtest_run_id.

        This verifies:
        1. Run is created and completed
        2. Trades are associated with the run via backtest_run_id
        3. GET /backtest/runs/{id}/trades returns the linked trades
        4. Trade count matches run results
        """
        run_id = None

        try:
            response = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "save_run": True},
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

            # Verify trades endpoint returns linked trades
            trades_response = await client.get(f"backtest/runs/{run_id}/trades")
            assert trades_response.status_code == 200
            trades_data = trades_response.json()

            # Verify trades have the correct backtest_run_id in database
            db_trades = await db_pool.fetch(
                "SELECT id, backtest_run_id FROM trades WHERE backtest_run_id = $1::uuid",
                run_id,
            )

            # CRITICAL: All trades with this run_id should be returned by the API
            assert len(db_trades) == trades_data["total"], (
                f"Database has {len(db_trades)} trades with backtest_run_id, "
                f"but API returned {trades_data['total']}"
            )

            # Should have at least one trade from our test data
            assert trades_data["total"] > 0, (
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
            json={"date": yesterday, "save_run": False},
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
                json={"date": yesterday, "save_run": True},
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
                    json={"date": date, "save_run": True},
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


class TestBacktestDashboardIntegration:
    """Tests for backtest → dashboard data flow.

    CRITICAL: These tests verify that:
    1. /positions/history shows only trades from the LATEST backtest run
    2. Multiple backtest runs for the same date don't accumulate
    3. The dashboard correctly reflects the most recent backtest results
    """

    TEST_DATE = "2025-01-17"  # Different date to avoid conflicts

    @pytest.fixture
    async def dashboard_test_data(self, db_pool):
        """Set up minimal data for dashboard integration test."""
        created_ids = {"alerts": [], "prices": []}
        from uuid import uuid4
        from decimal import Decimal
        from datetime import datetime as dt, timezone

        # Create price data
        price_sequence = [
            (5800.0, "14:30:00"),
            (5805.0, "14:35:00"),
            (5810.0, "14:40:00"),
            (5815.0, "14:45:00"),
            (5820.0, "14:50:00"),
        ]

        for price, time_str in price_sequence:
            ts = dt.strptime(f"{self.TEST_DATE} {time_str}", "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
            await db_pool.execute(
                """
                INSERT INTO prices (created_at, ticker, price, source)
                VALUES ($1, $2, $3, $4)
                """,
                ts,
                "SPX",
                Decimal(str(price)),
                "SCHWAB",
            )

        # Create a trade alert
        alert_id = uuid4()
        alert_ts = dt.strptime(f"{self.TEST_DATE} 14:40:00", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, direction, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            alert_id,
            alert_ts,
            "MES1",
            "REV",
            "bullish",
            Decimal("5810.0"),
            "REV|MES1|bullish|Test (80%)|5810.0",
        )
        created_ids["alerts"].append(alert_id)

        # Create confidence record
        confidence_id = uuid4()
        await db_pool.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, $3, $4, $5)
            """,
            confidence_id,
            alert_id,
            80,
            80,
            '{"tags": [], "action": "trade", "skip_reason": null}',
        )

        yield created_ids

        # Cleanup
        from datetime import datetime as dt, timezone

        await db_pool.execute(
            "DELETE FROM trade_alert_qualifications WHERE trade_alert_id = ANY($1::uuid[])",
            created_ids["alerts"],
        )
        await db_pool.execute(
            "DELETE FROM trade_alerts WHERE id = ANY($1::uuid[])",
            created_ids["alerts"],
        )
        test_dt_start = dt.strptime(f"{self.TEST_DATE} 00:00:00", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        test_dt_end = dt.strptime(f"{self.TEST_DATE} 23:59:59", "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        await db_pool.execute(
            "DELETE FROM prices WHERE ticker = 'SPX' AND created_at BETWEEN $1 AND $2",
            test_dt_start,
            test_dt_end,
        )

    @pytest.mark.asyncio
    async def test_positions_history_shows_latest_run_only(
        self, client, db_pool, dashboard_test_data
    ):
        """
        /positions/history should show only trades from the LATEST backtest run.

        This test:
        1. Runs a backtest and notes trade count
        2. Runs another backtest for the same date
        3. Verifies /positions/history shows trades from second run only, not accumulated
        """
        run_ids = []

        try:
            # First backtest
            response1 = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "save_run": True},
            )
            assert response1.status_code == 200
            data1 = response1.json()
            run_id1 = data1.get("run_id")
            if run_id1:
                run_ids.append(run_id1)

            # Second backtest (same date)
            response2 = await client.post(
                "backtest",
                json={"date": self.TEST_DATE, "save_run": True},
            )
            assert response2.status_code == 200
            data2 = response2.json()
            run_id2 = data2.get("run_id")
            if run_id2:
                run_ids.append(run_id2)

            if len(run_ids) < 2:
                pytest.skip("Need 2 backtest runs to test latest-only logic")

            # Get trades count from second run
            trades2_count = data2.get("total_trades", 0)

            # Get positions/history for the test date
            history_response = await client.get(
                "positions/history",
                params={"date": self.TEST_DATE},
            )
            assert history_response.status_code == 200
            history_data = history_response.json()

            # CRITICAL: history count should match LATEST run only, not sum of both runs
            # If we ran 2 backtests with X trades each, history should show X (not 2X)
            assert history_data["count"] == trades2_count, (
                f"positions/history shows {history_data['count']} trades but latest run had {trades2_count}. "
                f"This suggests trades from multiple runs are being accumulated instead of showing latest only."
            )

        finally:
            for run_id in run_ids:
                await client.delete(f"backtest/runs/{run_id}")
                await db_pool.execute("DELETE FROM trades WHERE backtest_run_id = $1::uuid", run_id)
