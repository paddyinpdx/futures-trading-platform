"""
Unit tests for AlertRepository.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

from uuid import uuid4

import pytest

from repositories.alerts import AlertRepository


@pytest.fixture
async def db_with_alerts(db):
    """Database connection with sample alert data."""
    # Insert sample trade alerts (traded is now computed via EXISTS on trades table)
    await db.execute("""
        INSERT INTO trade_alerts (ticker, source, direction, price, tv_alert_message, created_at)
        VALUES
            ('SPX', 'REV', 'bullish', 6000.00, 'Bullish pin bar', NOW()),
            ('SPX', 'REV', 'bearish', 6010.00, 'Bearish engulfing', NOW() - INTERVAL '1 hour'),
            ('SPY', 'REV', 'bullish', 600.00, 'Bullish hammer', NOW())
    """)

    # Insert sample level alerts
    await db.execute("""
        INSERT INTO level_alerts (ticker, source, level_name, level_price, current_price, distance, proximity_type, tv_alert_message, created_at)
        VALUES
            ('SPX', 'KDL', 'PrevHigh', 6050.00, 6045.00, 5.0, 'near', 'Approaching PrevHigh', NOW()),
            ('SPX', 'MA', '5m8EMA', 6005.00, 6005.00, 0.0, 'cross', 'Crossed 5m8EMA', NOW() - INTERVAL '1 hour')
    """)

    yield db


class TestGetTradeAlerts:
    """Tests for get_trade_alerts method."""

    @pytest.mark.asyncio
    async def test_returns_trade_alerts(self, db_with_alerts):
        """Should return trade alerts with expected fields."""
        repo = AlertRepository(db_with_alerts)

        alerts = await repo.get_trade_alerts()

        assert len(alerts) == 3
        # Check first alert has expected fields
        alert = alerts[0]
        assert "ticker" in alert
        assert "direction" in alert
        assert "timestamp" in alert
        # qualification_details comes from LEFT JOIN with trade_alert_qualifications (may be None)

    @pytest.mark.asyncio
    async def test_respects_limit(self, db_with_alerts):
        """Should respect the limit parameter."""
        repo = AlertRepository(db_with_alerts)

        alerts = await repo.get_trade_alerts(limit=1)

        assert len(alerts) == 1

    @pytest.mark.asyncio
    async def test_respects_offset(self, db_with_alerts):
        """Should respect the offset parameter."""
        repo = AlertRepository(db_with_alerts)

        # Get all alerts
        all_alerts = await repo.get_trade_alerts()
        # Get with offset
        offset_alerts = await repo.get_trade_alerts(offset=1)

        assert len(offset_alerts) == len(all_alerts) - 1

    @pytest.mark.asyncio
    async def test_orders_by_created_at_desc(self, db_with_alerts):
        """Should return alerts ordered by created_at descending."""
        repo = AlertRepository(db_with_alerts)

        alerts = await repo.get_trade_alerts()

        # Newest first
        for i in range(len(alerts) - 1):
            assert alerts[i]["timestamp"] >= alerts[i + 1]["timestamp"]


class TestSourceTickerPairFiltering:
    """Tests for source_ticker_pairs parameter in get_trade_alerts."""

    @pytest.fixture
    async def db_with_mixed_alerts(self, db):
        """Database with alerts from different source+ticker combinations."""
        await db.execute("""
            INSERT INTO trade_alerts (ticker, source, direction, price, tv_alert_message, created_at)
            VALUES
                ('SPX', 'REV', 'bullish', 6000.00, 'REV|SPX|bullish', NOW()),
                ('MES', 'REV', 'bearish', 5990.00, 'REV|MES|bearish', NOW() - INTERVAL '1 minute'),
                ('SPX', 'MAC', 'bearish', 6010.00, 'MAC|SPX|bearish', NOW() - INTERVAL '2 minutes'),
                ('MES', 'MAC', 'bullish', 5995.00, 'MAC|MES|bullish', NOW() - INTERVAL '3 minutes'),
                ('SPX', 'ORB', 'bullish', 6020.00, 'ORB|SPX|bullish', NOW() - INTERVAL '4 minutes')
        """)
        yield db

    @pytest.mark.asyncio
    async def test_no_filter_returns_all(self, db_with_mixed_alerts):
        """Without source_ticker_pairs, should return all alerts."""
        repo = AlertRepository(db_with_mixed_alerts)

        alerts = await repo.get_trade_alerts()

        assert len(alerts) == 5

    @pytest.mark.asyncio
    async def test_filters_by_source_and_ticker(self, db_with_mixed_alerts):
        """Should only return alerts matching (source, ticker) pairs."""
        repo = AlertRepository(db_with_mixed_alerts)

        # Only REV from SPX and MAC from MES
        pairs = {("REV", "SPX"), ("MAC", "MES")}
        alerts = await repo.get_trade_alerts(source_ticker_pairs=pairs)

        assert len(alerts) == 2
        sources_tickers = {(a["source"], a["ticker"]) for a in alerts}
        assert sources_tickers == {("REV", "SPX"), ("MAC", "MES")}

    @pytest.mark.asyncio
    async def test_same_source_different_ticker_excluded(self, db_with_mixed_alerts):
        """MAC for SPX should be excluded when only MAC for MES is configured."""
        repo = AlertRepository(db_with_mixed_alerts)

        # MAC only for MES, not SPX
        pairs = {("MAC", "MES")}
        alerts = await repo.get_trade_alerts(source_ticker_pairs=pairs)

        assert len(alerts) == 1
        assert alerts[0]["source"] == "MAC"
        assert alerts[0]["ticker"] == "MES"

    @pytest.mark.asyncio
    async def test_empty_set_returns_nothing(self, db_with_mixed_alerts):
        """Empty pair set should return no alerts."""
        repo = AlertRepository(db_with_mixed_alerts)

        alerts = await repo.get_trade_alerts(source_ticker_pairs=set())

        assert len(alerts) == 0

    @pytest.mark.asyncio
    async def test_filters_combined_with_limit(self, db_with_mixed_alerts):
        """Source+ticker filter should work with limit parameter."""
        repo = AlertRepository(db_with_mixed_alerts)

        pairs = {("REV", "SPX"), ("MAC", "SPX"), ("ORB", "SPX")}
        alerts = await repo.get_trade_alerts(source_ticker_pairs=pairs, limit=2)

        assert len(alerts) == 2
        # All should be SPX
        for a in alerts:
            assert a["ticker"] == "SPX"


class TestBacktestRunIdFiltering:
    """Tests for backtest_run_id parameter in get_trade_alerts.

    Validates explicit backtest filtering:
    - backtest_run_id=None → only live qualifications (actual mode)
    - backtest_run_id=UUID → prefer backtest quals, fall back to live (backtest mode)
    """

    @pytest.fixture
    async def db_with_backtest_quals(self, db):
        """Database with alerts having both live and backtest qualifications."""
        from tests.unit.conftest import insert_backtest_run

        # Create a completed backtest run
        await insert_backtest_run(db)
        run_id = (await db.fetchrow("SELECT id FROM backtest_runs LIMIT 1"))["id"]

        # Alert 1: has both live and backtest qualifications
        alert1_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, created_at)
            VALUES ($1, 'MES', 'REV', 'bullish', 6000.00, 'REV|MES|bullish|6000', NOW())
            """,
            alert1_id,
        )
        # Live qual (skip)
        live_qual1_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications
                (id, trade_alert_id, qualification_details, trade_skip_reason, backtest_run_id, created_at)
            VALUES ($1, $2, '{"action": "skip"}'::jsonb, 'opposing_conviction', NULL, NOW() - INTERVAL '1 hour')
            """,
            live_qual1_id,
            alert1_id,
        )
        # Backtest qual (trade)
        bt_qual1_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications
                (id, trade_alert_id, qualification_details, backtest_run_id, created_at)
            VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb, $3, NOW())
            """,
            bt_qual1_id,
            alert1_id,
            run_id,
        )

        # Alert 2: only has a live qualification (no backtest qual)
        alert2_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, created_at)
            VALUES ($1, 'MES', 'REV', 'bearish', 5990.00, 'REV|MES|bearish|5990', NOW() - INTERVAL '5 minutes')
            """,
            alert2_id,
        )
        live_qual2_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications
                (id, trade_alert_id, qualification_details, backtest_run_id, created_at)
            VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb, NULL, NOW())
            """,
            live_qual2_id,
            alert2_id,
        )

        # Alert 3: only has a backtest qualification (no live qual)
        alert3_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, created_at)
            VALUES ($1, 'MES', 'FVGREV', 'bullish', 6010.00, 'FVGREV|MES|bullish|6010', NOW() - INTERVAL '10 minutes')
            """,
            alert3_id,
        )
        bt_qual3_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications
                (id, trade_alert_id, qualification_details, backtest_run_id, created_at)
            VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb, $3, NOW())
            """,
            bt_qual3_id,
            alert3_id,
            run_id,
        )

        yield {
            "db": db,
            "run_id": run_id,
            "alert1_id": alert1_id,
            "alert2_id": alert2_id,
            "alert3_id": alert3_id,
            "live_qual1_id": live_qual1_id,
            "bt_qual1_id": bt_qual1_id,
            "live_qual2_id": live_qual2_id,
            "bt_qual3_id": bt_qual3_id,
        }

    @pytest.mark.asyncio
    async def test_actual_mode_uses_only_live_quals(self, db_with_backtest_quals):
        """Without backtest_run_id, should only use live qualifications."""
        data = db_with_backtest_quals
        repo = AlertRepository(data["db"])

        alerts = await repo.get_trade_alerts(backtest_run_id=None)

        # Alert 1: should use live qual (skip reason)
        alert1 = next(a for a in alerts if a["id"] == data["alert1_id"])
        assert alert1["trade_alert_qualification_id"] == data["live_qual1_id"]
        assert alert1["trade_skip_reason"] == "opposing_conviction"
        assert alert1["backtest_run_id"] is None

        # Alert 2: should use live qual
        alert2 = next(a for a in alerts if a["id"] == data["alert2_id"])
        assert alert2["trade_alert_qualification_id"] == data["live_qual2_id"]

        # Alert 3: only has backtest qual, so no qualification in actual mode
        alert3 = next(a for a in alerts if a["id"] == data["alert3_id"])
        assert alert3["trade_alert_qualification_id"] is None

    @pytest.mark.asyncio
    async def test_backtest_mode_prefers_backtest_quals(self, db_with_backtest_quals):
        """With backtest_run_id, should prefer backtest qual over live qual."""
        data = db_with_backtest_quals
        repo = AlertRepository(data["db"])

        alerts = await repo.get_trade_alerts(backtest_run_id=data["run_id"])

        # Alert 1: should use backtest qual (trade, not skip)
        alert1 = next(a for a in alerts if a["id"] == data["alert1_id"])
        assert alert1["trade_alert_qualification_id"] == data["bt_qual1_id"]
        assert alert1["trade_skip_reason"] is None
        assert alert1["backtest_run_id"] == data["run_id"]

        # Alert 3: should use backtest qual
        alert3 = next(a for a in alerts if a["id"] == data["alert3_id"])
        assert alert3["trade_alert_qualification_id"] == data["bt_qual3_id"]

    @pytest.mark.asyncio
    async def test_backtest_mode_falls_back_to_live_qual(self, db_with_backtest_quals):
        """With backtest_run_id, alerts without backtest qual should fall back to live."""
        data = db_with_backtest_quals
        repo = AlertRepository(data["db"])

        alerts = await repo.get_trade_alerts(backtest_run_id=data["run_id"])

        # Alert 2: only has live qual, should fall back to it
        alert2 = next(a for a in alerts if a["id"] == data["alert2_id"])
        assert alert2["trade_alert_qualification_id"] == data["live_qual2_id"]
        assert alert2["backtest_run_id"] is None

    @pytest.mark.asyncio
    async def test_traded_flag_respects_backtest_mode(self, db_with_backtest_quals):
        """Traded flag should reflect whether a trade exists for the shown qualification."""
        data = db_with_backtest_quals
        repo = AlertRepository(data["db"])

        # Create a trade linked to the backtest qual for alert 1
        trade_id = uuid4()
        await data["db"].execute(
            """
            INSERT INTO trades (id, ticker, direction, status, entry_price,
                              trade_alert_qualification_id, backtest_run_id,
                              trading_account, exit_settings)
            VALUES ($1, 'MES', 'long', 'open', 6000.00, $2, $3, 'test',
                   '{"stop_loss": {"initial": 10}}')
            """,
            trade_id,
            data["bt_qual1_id"],
            data["run_id"],
        )

        # In backtest mode, alert 1 should show traded=True
        bt_alerts = await repo.get_trade_alerts(backtest_run_id=data["run_id"])
        alert1_bt = next(a for a in bt_alerts if a["id"] == data["alert1_id"])
        assert alert1_bt["traded"] is True

        # In actual mode, alert 1 should show traded=False (trade is backtest, qual is live)
        actual_alerts = await repo.get_trade_alerts(backtest_run_id=None)
        alert1_actual = next(a for a in actual_alerts if a["id"] == data["alert1_id"])
        assert alert1_actual["traded"] is False


class TestGetLevelAlerts:
    """Tests for get_level_alerts method."""

    @pytest.mark.asyncio
    async def test_returns_level_alerts(self, db_with_alerts):
        """Should return level alerts with expected fields."""
        repo = AlertRepository(db_with_alerts)

        alerts = await repo.get_level_alerts()

        assert len(alerts) == 2
        alert = alerts[0]
        assert "level_name" in alert
        assert "level_price" in alert
        assert "proximity_type" in alert

    @pytest.mark.asyncio
    async def test_respects_limit(self, db_with_alerts):
        """Should respect the limit parameter."""
        repo = AlertRepository(db_with_alerts)

        alerts = await repo.get_level_alerts(limit=1)

        assert len(alerts) == 1


class TestGetAlertById:
    """Tests for get_alert_by_id method."""

    @pytest.mark.asyncio
    async def test_returns_alert_when_found(self, db_with_alerts):
        """Should return the alert when it exists."""
        repo = AlertRepository(db_with_alerts)

        # Get an alert ID
        row = await db_with_alerts.fetchrow("SELECT id FROM trade_alerts LIMIT 1")

        alert = await repo.get_alert_by_id(row["id"])

        assert alert is not None
        assert alert["id"] == row["id"]

    @pytest.mark.asyncio
    async def test_returns_none_when_not_found(self, db):
        """Should return None when alert doesn't exist."""
        repo = AlertRepository(db)

        alert = await repo.get_alert_by_id(uuid4())

        assert alert is None


# =========================================================================
# Storage Method Tests (for methods moved from TradeManager)
# =========================================================================


class TestStoreTradeAlert:
    """Tests for store_trade_alert method."""

    @pytest.mark.asyncio
    async def test_stores_new_alert(self, db):
        """Should store a new trade alert and return its ID."""
        repo = AlertRepository(db)

        alert = {
            "ticker": "SPX",
            "source": "REV",
            "direction": "bullish",
            "price": 6000.00,
            "message": "Bullish signal",
            "icons": "🔥",
        }

        alert_id, is_new = await repo.store_trade_alert(alert)

        assert alert_id is not None
        assert is_new is True

        # Verify alert was stored
        row = await db.fetchrow("SELECT * FROM trade_alerts WHERE id = $1", alert_id)
        assert row["ticker"] == "SPX"
        assert row["direction"] == "bullish"

    @pytest.mark.asyncio
    async def test_deduplicates_recent_alerts(self, db):
        """Should return existing ID for duplicate alert within 60 seconds."""
        repo = AlertRepository(db)

        alert = {
            "ticker": "SPX",
            "source": "REV",
            "direction": "bullish",
            "price": 6000.00,
            "message": "Bullish signal",
        }

        first_id, first_is_new = await repo.store_trade_alert(alert)
        second_id, second_is_new = await repo.store_trade_alert(alert)

        assert first_id == second_id
        assert first_is_new is True
        assert second_is_new is False

    @pytest.mark.asyncio
    async def test_stores_alert_with_custom_timestamp(self, db):
        """Should store alert with custom timestamp."""
        repo = AlertRepository(db)

        alert = {
            "ticker": "SPX",
            "source": "REV",
            "direction": "bullish",
            "price": 6000.00,
            "message": "Bullish signal",
            "timestamp": "2025-01-02T10:30:00-08:00",
        }

        alert_id, is_new = await repo.store_trade_alert(alert)

        assert is_new is True
        row = await db.fetchrow("SELECT * FROM trade_alerts WHERE id = $1", alert_id)
        assert row is not None


class TestStoreLevelAlert:
    """Tests for store_level_alert method."""

    @pytest.mark.asyncio
    async def test_stores_level_alert(self, db):
        """Should store a level proximity alert."""
        repo = AlertRepository(db)

        alert_id = await repo.store_level_alert(
            ticker="SPX",
            source="KDL",
            level_name="PrevHigh",
            level_price=6050.00,
            current_price=6045.00,
            distance=5.0,
            proximity_type="near",
            tv_alert_message="Approaching PrevHigh",
            icons="⚠️",
        )

        assert alert_id is not None

        row = await db.fetchrow("SELECT * FROM level_alerts WHERE id = $1", alert_id)
        assert row["level_name"] == "PrevHigh"
        assert float(row["level_price"]) == 6050.00


class TestStoreConfidence:
    """Tests for store_qualification method."""

    @pytest.mark.asyncio
    async def test_stores_confidence_record(self, db):
        """Should store a confidence record with qualification details."""
        repo = AlertRepository(db)

        # First create an alert
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": "SPX",
                "source": "REV",
                "direction": "bullish",
                "price": 6000.00,
            }
        )

        # Create a mock qualification result
        class MockQualificationResult:
            action = "trade"
            skip_reason = None
            tags = ["level_support"]
            nearest_support = 5990.0
            nearest_resistance = 6010.0
            directional_bias = "bullish"
            qualification_trace = [{"step": "start", "result": "proceed"}]
            congestion_levels = None
            opposing_conviction_details = None

        result = MockQualificationResult()

        conf_id = await repo.store_qualification(alert_id, result)

        assert conf_id is not None

        row = await db.fetchrow("SELECT * FROM trade_alert_qualifications WHERE id = $1", conf_id)
        assert row is not None
        assert row["trade_alert_id"] == alert_id

    @pytest.mark.asyncio
    async def test_stores_skip_reason_in_column(self, db):
        """Should store skip_reason in trade_skip_reason column when qualification skips."""
        repo = AlertRepository(db)

        # First create an alert
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": "SPX",
                "source": "REV",
                "direction": "bullish",
                "price": 6000.00,
            }
        )

        # Create a mock qualification result with skip
        class MockSkipResult:
            action = "skip"
            skip_reason = "score 40 < min 49"
            tags = ["below_min_score:40<49"]
            nearest_support = None
            nearest_resistance = None
            directional_bias = None
            qualification_trace = [{"step": "min_score_check", "result": "disqualified"}]
            congestion_levels = None
            opposing_conviction_details = None

        result = MockSkipResult()

        conf_id = await repo.store_qualification(alert_id, result)

        row = await db.fetchrow("SELECT * FROM trade_alert_qualifications WHERE id = $1", conf_id)
        assert row["trade_skip_reason"] == "score 40 < min 49"

    @pytest.mark.asyncio
    async def test_stores_skip_reason_for_backtest(self, db):
        """Should store skip_reason for backtest qualifications (not just live)."""
        import json
        from uuid import uuid4

        repo = AlertRepository(db)
        backtest_run_id = uuid4()

        # Create a backtest run first
        await db.execute(
            """
            INSERT INTO backtest_runs (id, status, date_range_start, date_range_end, config_snapshot)
            VALUES ($1, 'running', CURRENT_DATE, CURRENT_DATE, $2)
            """,
            backtest_run_id,
            json.dumps({"test": True}),
        )

        # Create an alert
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": "SPX",
                "source": "REV",
                "direction": "bullish",
                "price": 6000.00,
            }
        )

        # Create a mock qualification result with skip
        class MockSkipResult:
            action = "skip"
            skip_reason = "score 40 < min 49"
            tags = ["below_min_score:40<49"]
            nearest_support = None
            nearest_resistance = None
            directional_bias = None
            qualification_trace = [{"step": "min_score_check", "result": "disqualified"}]
            congestion_levels = None
            opposing_conviction_details = None

        result = MockSkipResult()

        conf_id = await repo.store_qualification(alert_id, result, backtest_run_id=backtest_run_id)

        row = await db.fetchrow("SELECT * FROM trade_alert_qualifications WHERE id = $1", conf_id)
        assert row["trade_skip_reason"] == "score 40 < min 49"
        assert row["backtest_run_id"] == backtest_run_id


class TestStoreLevel:
    """Tests for store_level method."""

    @pytest.mark.asyncio
    async def test_stores_new_level(self, db):
        """Should store a new level."""
        repo = AlertRepository(db)

        await repo.store_level(
            ticker="SPX", name="vwap", price=6000.00, source="MA", display_name="VWAP"
        )

        row = await db.fetchrow("SELECT * FROM levels WHERE ticker = 'SPX' AND name = 'vwap'")
        assert row is not None
        assert float(row["price"]) == 6000.00

    @pytest.mark.asyncio
    async def test_always_inserts_even_with_same_price(self, db):
        """Always inserts a new row so created_at tracks last received time (for staleness checks)."""
        repo = AlertRepository(db)

        await repo.store_level(ticker="SPX", name="vwap", price=6000.00)
        await repo.store_level(ticker="SPX", name="vwap", price=6000.00)

        rows = await db.fetch("SELECT * FROM levels WHERE ticker = 'SPX' AND name = 'vwap'")
        assert len(rows) == 2

    @pytest.mark.asyncio
    async def test_stores_new_price(self, db):
        """Should store level when price changes."""
        repo = AlertRepository(db)

        await repo.store_level(ticker="SPX", name="vwap", price=6000.00)
        await repo.store_level(ticker="SPX", name="vwap", price=6005.00)

        rows = await db.fetch(
            "SELECT * FROM levels WHERE ticker = 'SPX' AND name = 'vwap' ORDER BY created_at"
        )
        assert len(rows) == 2


class TestStoreZone:
    """Tests for store_zone method."""

    @pytest.mark.asyncio
    async def test_stores_bull_fvg_as_demand(self, db):
        """Should convert bull_fvg to demand zone."""
        repo = AlertRepository(db)

        await repo.store_zone(ticker="SPX", zone_type="bull_fvg", top=6010.00, bottom=6000.00)

        row = await db.fetchrow("SELECT * FROM zones WHERE ticker = 'SPX'")
        assert row["name"] == "demand"

    @pytest.mark.asyncio
    async def test_stores_bear_fvg_as_supply(self, db):
        """Should convert bear_fvg to supply zone."""
        repo = AlertRepository(db)

        await repo.store_zone(ticker="SPX", zone_type="bear_fvg", top=6010.00, bottom=6000.00)

        row = await db.fetchrow("SELECT * FROM zones WHERE ticker = 'SPX'")
        assert row["name"] == "supply"

    @pytest.mark.asyncio
    async def test_skips_duplicate_zone(self, db):
        """Should not store duplicate zone within price tolerance."""
        repo = AlertRepository(db)

        await repo.store_zone(ticker="SPX", zone_type="demand", top=6010.00, bottom=6000.00)
        await repo.store_zone(ticker="SPX", zone_type="demand", top=6010.10, bottom=6000.10)

        rows = await db.fetch("SELECT * FROM zones WHERE ticker = 'SPX'")
        assert len(rows) == 1


class TestStoreTvidColumns:
    """Tests for alert_tvid and zone_tvid columns on trade_alerts, and tvid on zones."""

    @pytest.mark.asyncio
    async def test_trade_alert_stores_alert_tvid(self, db):
        """alert_tvid from parsed alert should persist to the DB column."""
        repo = AlertRepository(db)
        alert_id, is_new = await repo.store_trade_alert(
            {
                "type": "trade_alert",
                "message": "REV|384729|MES1!|bullish|Engulfment|78|6950|6965|6948|6963",
                "ticker": "MES",
                "source": "REV",
                "direction": "bullish",
                "price": 6963.0,
                "alert_tvid": "384729",
            }
        )
        assert is_new
        row = await db.fetchrow(
            "SELECT alert_tvid, zone_tvid FROM trade_alerts WHERE id = $1", alert_id
        )
        assert row["alert_tvid"] == "384729"
        assert row["zone_tvid"] is None

    @pytest.mark.asyncio
    async def test_fvgrev_stores_zone_tvid(self, db):
        """FVGREV alerts should persist both alert_tvid and zone_tvid."""
        repo = AlertRepository(db)
        alert_id, is_new = await repo.store_trade_alert(
            {
                "type": "trade_alert",
                "message": "FVGREV|192837|SPX|bullish|6911.5|Demand zone|6905|6875|6900|09:45|654321",
                "ticker": "SPX",
                "source": "FVGREV",
                "direction": "bullish",
                "price": 6911.5,
                "alert_tvid": "192837",
                "zone_tvid": "654321",
            }
        )
        assert is_new
        row = await db.fetchrow(
            "SELECT alert_tvid, zone_tvid FROM trade_alerts WHERE id = $1", alert_id
        )
        assert row["alert_tvid"] == "192837"
        assert row["zone_tvid"] == "654321"

    @pytest.mark.asyncio
    async def test_zone_stores_tvid(self, db):
        """Zone tvid should persist to the zones.tvid column."""
        repo = AlertRepository(db)
        zone_id = await repo.store_zone(
            ticker="MES",
            zone_type="bull_fvg",
            top=6055.00,
            bottom=6050.00,
            source="FVG",
            tv_alert_message="FVGNEW|654321|MES|demand|6055|6050",
            tvid="654321",
        )
        assert zone_id is not None
        row = await db.fetchrow("SELECT tvid FROM zones WHERE id = $1", zone_id)
        assert row["tvid"] == "654321"

    @pytest.mark.asyncio
    async def test_fvgrev_stores_invalid_price_from_metadata(self, db):
        """fvgrev_invalid_price column should be populated from metadata.cancel_pending_price."""
        repo = AlertRepository(db)
        alert_id, is_new = await repo.store_trade_alert(
            {
                "type": "trade_alert",
                "message": "FVGREV|192837|SPX|bullish|6911.5|Demand zone|6905|6875|6900|09:45|654321",
                "ticker": "SPX",
                "source": "FVGREV",
                "direction": "bullish",
                "price": 6911.5,
                "alert_tvid": "192837",
                "zone_tvid": "654321",
                "metadata": {"cancel_pending_price": 6905.0, "confirm_time": "09:45"},
            }
        )
        assert is_new
        row = await db.fetchrow(
            "SELECT fvgrev_invalid_price FROM trade_alerts WHERE id = $1", alert_id
        )
        assert float(row["fvgrev_invalid_price"]) == 6905.0

    @pytest.mark.asyncio
    async def test_non_fvgrev_has_null_invalid_price(self, db):
        """Non-FVGREV alerts should have NULL fvgrev_invalid_price even with metadata."""
        repo = AlertRepository(db)
        alert_id, _ = await repo.store_trade_alert(
            {
                "type": "trade_alert",
                "message": "REV|384729|MES1!|bullish|Engulfment|78|6950|6965|6948|6963",
                "ticker": "MES",
                "source": "REV",
                "direction": "bullish",
                "price": 6963.0,
                "alert_tvid": "384729",
                "metadata": {
                    "confidence": 78.0,
                    "alert_candle_open": 6950.0,
                    "alert_candle_high": 6965.0,
                    "alert_candle_low": 6948.0,
                    "alert_candle_close": 6963.0,
                },
            }
        )
        row = await db.fetchrow(
            "SELECT fvgrev_invalid_price FROM trade_alerts WHERE id = $1", alert_id
        )
        assert row["fvgrev_invalid_price"] is None


class TestStoreGap:
    """Tests for store_gap method."""

    @pytest.mark.asyncio
    async def test_stores_gap(self, db):
        """Should store gap information."""
        repo = AlertRepository(db)

        await repo.store_gap(ticker="SPX", distance=15.0, direction="up", fill_price=5990.00)

        row = await db.fetchrow("SELECT * FROM gaps WHERE ticker = 'SPX'")
        assert row is not None
        assert float(row["distance"]) == 15.0

    @pytest.mark.asyncio
    async def test_closes_previous_gaps(self, db):
        """Should mark previous unfilled gaps as filled."""
        repo = AlertRepository(db)

        # Insert first gap with explicit earlier timestamp to avoid unique constraint
        # (store_gap uses NOW() which is fixed within a transaction)
        await db.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at)
            VALUES ('SPX', 10.0, 'up', 5990.00, NOW() - INTERVAL '1 hour')
            """
        )
        await repo.store_gap(ticker="SPX", distance=15.0, direction="down", fill_price=6010.00)

        # First gap should be filled
        rows = await db.fetch("SELECT * FROM gaps WHERE ticker = 'SPX' ORDER BY created_at")
        assert rows[0]["filled_at"] is not None
        assert rows[1]["filled_at"] is None


class TestMarkFilledGaps:
    """Tests for mark_filled_gaps method."""

    @pytest.mark.asyncio
    async def test_fills_up_gap(self, db):
        """Should fill up gap when price drops to fill level."""
        repo = AlertRepository(db)

        await repo.store_gap(ticker="SPX", distance=10.0, direction="up", fill_price=5990.00)

        filled = await repo.mark_filled_gaps("SPX", 5985.00)

        assert len(filled) == 1
        assert filled[0]["direction"] == "up"

    @pytest.mark.asyncio
    async def test_fills_down_gap(self, db):
        """Should fill down gap when price rises to fill level."""
        repo = AlertRepository(db)

        await repo.store_gap(ticker="SPX", distance=10.0, direction="down", fill_price=6010.00)

        filled = await repo.mark_filled_gaps("SPX", 6015.00)

        assert len(filled) == 1
        assert filled[0]["direction"] == "down"

    @pytest.mark.asyncio
    async def test_no_fill_when_price_not_reached(self, db):
        """Should not fill gap when price doesn't reach fill level."""
        repo = AlertRepository(db)

        await repo.store_gap(ticker="SPX", distance=10.0, direction="up", fill_price=5990.00)

        filled = await repo.mark_filled_gaps("SPX", 6000.00)

        assert len(filled) == 0


# =========================================================================
# Trade Approval Required Tests
# =========================================================================


class TestTradeApprovalRequired:
    """Tests for trade_approval_required field in get_trade_alerts."""

    @pytest.mark.asyncio
    async def test_returns_approval_required_true_when_pending_trade_requires_approval(self, db):
        """Should return trade_approval_required=True when linked pending trade has approval_required=True."""
        repo = AlertRepository(db)

        # Create a trade alert
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": "SPX",
                "source": "REV",
                "direction": "bullish",
                "price": 6000.00,
                "message": "Bullish signal with restriction",
            }
        )

        # Create confidence record
        conf_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details, created_at)
            VALUES ($1, $2, '{"action": "trade"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        # Create pending trade with approval_required=True
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (id, ticker, direction, status, entry_price,
                              trade_alert_qualification_id,
                              approval_required, trading_account, exit_settings)
            VALUES ($1, 'SPX', 'long', 'pending', 6000.00, $2, TRUE, 'test',
                   '{"stop_loss": {"price": 5970}, "take_profit": {"static_price": 6050}}')
        """,
            trade_id,
            conf_id,
        )

        # Get trade alerts
        alerts = await repo.get_trade_alerts()

        # Find our alert
        alert = next((a for a in alerts if a["id"] == alert_id), None)
        assert alert is not None
        assert alert["trade_approval_required"] is True

    @pytest.mark.asyncio
    async def test_returns_approval_required_false_when_pending_trade_no_approval(self, db):
        """Should return trade_approval_required=False when linked pending trade has approval_required=False."""
        repo = AlertRepository(db)

        # Create a trade alert
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": "SPX",
                "source": "REV",
                "direction": "bullish",
                "price": 6000.00,
                "message": "Normal bullish signal",
            }
        )

        # Create confidence record
        conf_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details, created_at)
            VALUES ($1, $2, '{"action": "trade"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        # Create pending trade with approval_required=False (default)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (id, ticker, direction, status, entry_price,
                              trade_alert_qualification_id,
                              approval_required, trading_account, exit_settings)
            VALUES ($1, 'SPX', 'long', 'pending', 6000.00, $2, FALSE, 'test',
                   '{"stop_loss": {"price": 5970}, "take_profit": {"static_price": 6050}}')
        """,
            trade_id,
            conf_id,
        )

        # Get trade alerts
        alerts = await repo.get_trade_alerts()

        # Find our alert
        alert = next((a for a in alerts if a["id"] == alert_id), None)
        assert alert is not None
        assert alert["trade_approval_required"] is False

    @pytest.mark.asyncio
    async def test_returns_approval_required_none_when_no_pending_trade(self, db):
        """Should return trade_approval_required=None when no pending trade exists."""
        repo = AlertRepository(db)

        # Create a trade alert
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": "SPX",
                "source": "REV",
                "direction": "bullish",
                "price": 6000.00,
                "message": "Signal with no trade",
            }
        )

        # Create confidence record but NO trade
        conf_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details, created_at)
            VALUES ($1, $2, '{"action": "skip", "reason": "Low confidence"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        # Get trade alerts
        alerts = await repo.get_trade_alerts()

        # Find our alert - trade_approval_required is False when no pending trade
        alert = next((a for a in alerts if a["id"] == alert_id), None)
        assert alert is not None
        assert alert["trade_approval_required"] is False

    @pytest.mark.asyncio
    async def test_approval_required_not_returned_for_open_trades(self, db):
        """Should not return approval_required for open trades (only pending)."""
        repo = AlertRepository(db)

        # Create a trade alert
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": "SPX",
                "source": "REV",
                "direction": "bullish",
                "price": 6000.00,
                "message": "Signal with open trade",
            }
        )

        # Create confidence record
        conf_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details, created_at)
            VALUES ($1, $2, '{"action": "trade"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        # Create OPEN trade (not pending) with approval_required=True
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (id, ticker, direction, status, entry_price,
                              trade_alert_qualification_id,
                              approval_required, trading_account, exit_settings)
            VALUES ($1, 'SPX', 'long', 'open', 6000.00, $2, TRUE, 'test',
                   '{"stop_loss": {"price": 5970}, "take_profit": {"static_price": 6050}}')
        """,
            trade_id,
            conf_id,
        )

        # Get trade alerts
        alerts = await repo.get_trade_alerts()

        # Find our alert - trade_approval_required is False because trade is 'open' not 'pending'
        alert = next((a for a in alerts if a["id"] == alert_id), None)
        assert alert is not None
        assert alert["trade_approval_required"] is False
