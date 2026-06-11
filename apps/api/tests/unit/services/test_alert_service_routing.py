"""
Unit tests for alert service routing.

Tests the complete flow from alert message to correct database table:
- TRADE alerts (FVGREV, BBREV, PWR) → AlertRepository → trade_alerts table
- CONTEXT alerts (KDL, VPL, MA, FVG) → AlertRepository/ZoneRepository → levels/zones tables
- PROXIMITY alerts (unknown sources) → LevelAlertRepository → level_alerts table

Following CLAUDE-testing.md guidelines:
- Uses real database (db fixture from testcontainers)
- Uses REAL repositories (not mocked)
- Verifies database state, not just return values
- Verifies data is in CORRECT table and NOT in wrong tables
- Automatic cleanup via transaction rollback
"""

import pytest

from repositories.alerts import AlertRepository


class TestTradeAlertRouting:
    """
    Test that TRADE alerts are stored correctly via AlertRepository.

    TRADE alert sources: FVGREV, BBREV_CROSS, PWR
    Target table: trade_alerts
    """

    @pytest.mark.asyncio
    async def test_fvgrev_alert_stored_in_trade_alerts_table(self, db):
        """
        FVGREV alert should be stored in trade_alerts table.
        """
        ticker = "SPX"
        source = "FVGREV"

        repo = AlertRepository(db)
        alert_dict = {
            "ticker": ticker,
            "source": source,
            "direction": "bullish",
            "price": 6050.00,
            "message": "FVGREV|SPX|bullish|6050|Demand zone reversal|6045|6040|6048|09:45",
            "icons": "📈",
        }

        alert_id, is_new = await repo.store_trade_alert(alert_dict, "America/Los_Angeles")

        # Verify in trade_alerts table
        row = await db.fetchrow(
            "SELECT * FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row is not None, "FVGREV alert should be in trade_alerts table"
        assert row["ticker"] == ticker
        assert row["source"] == source
        assert row["bias"] == "bullish"

        # Verify NOT in levels table
        levels_count = await db.fetchval(
            "SELECT COUNT(*) FROM levels WHERE tv_alert_message LIKE '%FVGREV|SPX%'"
        )
        assert levels_count == 0, "FVGREV alert should NOT be in levels table"

        # Verify NOT in level_alerts table
        level_alerts_count = await db.fetchval(
            "SELECT COUNT(*) FROM level_alerts WHERE source = 'FVGREV' AND ticker = $1",
            ticker,
        )
        assert level_alerts_count == 0, "FVGREV alert should NOT be in level_alerts table"

    @pytest.mark.asyncio
    async def test_all_trade_sources_stored_in_trade_alerts(self, db):
        """
        All TRADE alert sources go to trade_alerts.
        """
        trade_sources = ["FVGREV", "BBREV_CROSS"]
        repo = AlertRepository(db)

        for source in trade_sources:
            alert_dict = {
                "ticker": "SPX",
                "source": source,
                "direction": "bullish",
                "price": 6050.00,
                "message": f"{source}|SPX|bullish|Test|75|6050.00",
                "icons": "📈",
            }
            alert_id, _ = await repo.store_trade_alert(alert_dict, "America/Los_Angeles")

            # Verify in trade_alerts
            row = await db.fetchrow("SELECT source FROM trade_alerts WHERE id = $1", alert_id)
            assert row is not None, f"{source} should be stored in trade_alerts"
            assert row["source"] == source

            # Verify NOT in level_alerts
            count = await db.fetchval("SELECT COUNT(*) FROM level_alerts WHERE source = $1", source)
            assert count == 0, f"{source} should NOT be in level_alerts"


class TestPowerMoveAlertRouting:
    """
    End-to-end routing for the power-move.pine sources (PWR, VREV, PIN, E).

    Mirrors the CSV upload routing pattern called out in CLAUDE-testing.md:
    a wire is added in many places (TRADE_ALERT_SOURCES, parser, handler,
    backfill SOURCE_TO_TYPE) and a router-only mistake would silently send
    rows to the wrong table. This test goes through the full parse → store
    path and confirms the row lands in trade_alerts with the right metadata.
    """

    @pytest.mark.asyncio
    async def test_pwr_alert_parsed_and_stored(self, db):
        """PWR webhook payload → parse_trade_alert → AlertRepository → trade_alerts row.

        Verifies the payload metadata fields (range_multiple, body_multiple,
        tail_ratio, displacement, vrev_gap, alert_candle_*) survive the round-trip.
        """
        from services.alerts._parser import parse_trade_alert

        payload = "PWR|123456|MNQ1!|bullish|2.45|2.87|0.15|y|26000.00|26020.00|25995.00|26015.00|0"
        parsed = parse_trade_alert(payload)

        assert parsed.get("source") == "PWR"
        assert parsed.get("direction") == "bullish"
        assert parsed.get("alert_tvid") == "123456"
        assert parsed.get("price") == 26015.00

        repo = AlertRepository(db)
        alert_dict = {
            "ticker": parsed["ticker"],
            "source": parsed["source"],
            "direction": parsed["direction"],
            "price": parsed["price"],
            "message": payload,
            "metadata": parsed.get("metadata"),
            "alert_tvid": parsed.get("alert_tvid"),
        }
        alert_id, is_new = await repo.store_trade_alert(alert_dict, "America/Los_Angeles")
        assert is_new, "Fresh PWR alert should not be a duplicate"

        # Row landed in trade_alerts with full payload preserved
        row = await db.fetchrow(
            "SELECT source, bias, price, ticker, alert_tvid, metadata, tv_alert_message "
            "FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row is not None, "PWR alert should be in trade_alerts table"
        assert row["source"] == "PWR"
        assert row["bias"] == "bullish"
        assert float(row["price"]) == 26015.00
        assert row["alert_tvid"] == "123456"
        assert row["tv_alert_message"] == payload

        # Metadata is JSONB — repo serializes; load back as dict
        import json

        meta = row["metadata"]
        if isinstance(meta, str):
            meta = json.loads(meta)
        assert meta["range_multiple"] == 2.45
        assert meta["body_multiple"] == 2.87
        assert meta["tail_ratio"] == 0.15
        assert meta["displacement"] is True
        assert meta["vrev_gap"] == 0
        assert meta["alert_candle_open"] == 26000.00
        assert meta["alert_candle_high"] == 26020.00
        assert meta["alert_candle_low"] == 25995.00
        assert meta["alert_candle_close"] == 26015.00

        # Critical: did NOT land in the wrong tables
        wrong_levels = await db.fetchval("SELECT COUNT(*) FROM levels WHERE source = 'PWR'")
        assert wrong_levels == 0, "PWR must NOT be stored in levels table"
        wrong_proximity = await db.fetchval(
            "SELECT COUNT(*) FROM level_alerts WHERE source = 'PWR'"
        )
        assert wrong_proximity == 0, "PWR must NOT be stored in level_alerts table"

    @pytest.mark.asyncio
    async def test_vrev_alert_parsed_and_stored_with_gap_metadata(self, db):
        """VREV alert preserves vrev_gap metadata (1 = sandwich variant)."""
        from services.alerts._parser import parse_trade_alert

        payload = "VREV|222222|MES1!|bearish|1.40|1.80|0.12|n|6050.00|6055.00|6020.00|6025.00|1"
        parsed = parse_trade_alert(payload)
        assert parsed.get("source") == "VREV"
        assert parsed.get("direction") == "bearish"

        repo = AlertRepository(db)
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": parsed["ticker"],
                "source": parsed["source"],
                "direction": parsed["direction"],
                "price": parsed["price"],
                "message": payload,
                "metadata": parsed.get("metadata"),
                "alert_tvid": parsed.get("alert_tvid"),
            },
            "America/Los_Angeles",
        )

        row = await db.fetchrow(
            "SELECT source, metadata FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row["source"] == "VREV"

        import json

        meta = row["metadata"]
        if isinstance(meta, str):
            meta = json.loads(meta)
        assert meta["vrev_gap"] == 1, "VREV sandwich gap (1) preserved through DB round-trip"

    @pytest.mark.asyncio
    async def test_pin_alert_parsed_and_stored(self, db):
        """PIN alert shares the power-move payload format and routes to trade_alerts."""
        from services.alerts._parser import parse_trade_alert

        payload = "PIN|444444|MNQ1!|bullish|1.20|0.25|0.05|n|25500.00|25520.00|25480.00|25515.00|0"
        parsed = parse_trade_alert(payload)
        assert parsed.get("source") == "PIN"
        assert parsed.get("direction") == "bullish"

        repo = AlertRepository(db)
        alert_id, _ = await repo.store_trade_alert(
            {
                "ticker": parsed["ticker"],
                "source": parsed["source"],
                "direction": parsed["direction"],
                "price": parsed["price"],
                "message": payload,
                "metadata": parsed.get("metadata"),
                "alert_tvid": parsed.get("alert_tvid"),
            },
            "America/Los_Angeles",
        )

        row = await db.fetchrow(
            "SELECT source, bias, price FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row["source"] == "PIN"
        assert row["bias"] == "bullish"
        assert float(row["price"]) == 25515.00

    @pytest.mark.asyncio
    async def test_all_power_sources_route_to_trade_alerts(self, db):
        """All power-move sources route to trade_alerts and not to other tables."""
        from services.alerts._parser import parse_trade_alert

        repo = AlertRepository(db)
        sources = ("PWR", "PIN", "VREV", "E")
        # Each source's payload — only the prefix differs
        for src in sources:
            payload = (
                f"{src}|{int('999000') + sources.index(src)}|MNQ1!|bullish|"
                f"2.0|2.5|0.10|y|100.00|110.00|99.00|107.50|0"
            )
            parsed = parse_trade_alert(payload)
            assert parsed.get("source") == src

            alert_id, _ = await repo.store_trade_alert(
                {
                    "ticker": parsed["ticker"],
                    "source": parsed["source"],
                    "direction": parsed["direction"],
                    "price": parsed["price"],
                    "message": payload,
                    "metadata": parsed.get("metadata"),
                    "alert_tvid": parsed.get("alert_tvid"),
                },
                "America/Los_Angeles",
            )

            row = await db.fetchrow("SELECT source FROM trade_alerts WHERE id = $1", alert_id)
            assert row is not None and row["source"] == src

            # Negative checks
            assert await db.fetchval("SELECT COUNT(*) FROM levels WHERE source = $1", src) == 0
            assert (
                await db.fetchval("SELECT COUNT(*) FROM level_alerts WHERE source = $1", src) == 0
            )


class TestFVGCBORouting:
    """Routing for the FVGCBO (FVG compression-breakout) source.

    Regression guard for the incident where FVGCBO was added to the shared
    TRADE_ALERT_SOURCES + parser but NOT the handler's allowlist, so the
    webhook routed it to the trade stream while the API silently demoted it to
    level_alerts. Goes through the full parse → store path and confirms the
    trailing-JSON gate inputs survive the round-trip.
    """

    @pytest.mark.asyncio
    async def test_fvgcbo_parsed_and_stored_in_trade_alerts(self, db):
        from services.alerts._parser import parse_trade_alert

        payload = (
            "FVGCBO|2606101600|MNQ1!|bearish|28367.75|2606101600|28469.75|28493.5|"
            "16:05|1H|5|"
            '{"zone_boundary":28469.75,"b1_body_ratio":0.40,"break_atr":0.778}'
        )
        parsed = parse_trade_alert(payload)

        assert parsed.get("source") == "FVGCBO"
        assert parsed.get("direction") == "bearish"
        assert parsed.get("price") == 28367.75
        assert parsed.get("zone_tvid") == "2606101600"

        repo = AlertRepository(db)
        alert_id, is_new = await repo.store_trade_alert(
            {
                "ticker": parsed["ticker"],
                "source": parsed["source"],
                "direction": parsed["direction"],
                "price": parsed["price"],
                "message": payload,
                "metadata": parsed.get("metadata"),
                "alert_tvid": parsed.get("alert_tvid"),
                "zone_tvid": parsed.get("zone_tvid"),
            },
            "America/Los_Angeles",
        )
        assert is_new, "Fresh FVGCBO alert should not be a duplicate"

        row = await db.fetchrow(
            "SELECT source, bias, price, ticker, metadata FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row is not None, "FVGCBO alert should be in trade_alerts table"
        assert row["source"] == "FVGCBO"
        assert row["bias"] == "bearish"
        assert float(row["price"]) == 28367.75

        import json

        meta = row["metadata"]
        if isinstance(meta, str):
            meta = json.loads(meta)
        assert float(meta["zone_low"]) == 28469.75
        assert float(meta["zone_high"]) == 28493.5
        assert meta["zone_boundary"] == 28469.75
        assert meta["b1_body_ratio"] == 0.40

        # Critical: did NOT land in level_alerts (the incident's symptom)
        wrong_proximity = await db.fetchval(
            "SELECT COUNT(*) FROM level_alerts WHERE source = 'FVGCBO'"
        )
        assert wrong_proximity == 0, "FVGCBO must NOT be stored in level_alerts table"


class TestContextAlertRouting:
    """
    Test that CONTEXT alerts are stored correctly via repositories.

    CONTEXT alert sources: KDL, VPL, MA, RVW, 2DVW, FVGNEW, FVGFILL
    Target tables: levels, zones, gaps
    """

    @pytest.mark.asyncio
    async def test_level_stored_in_levels_table(self, db):
        """
        MA level alert should be stored in levels table.
        """
        ticker = "MES"
        source = "MA"

        repo = AlertRepository(db)
        await repo.store_level(
            ticker=ticker,
            name="5m8EMA",
            price=6048.75,
            source=source,
            display_name="5m 8 EMA",
            tv_alert_message="MA|MES|5m8EMA|6048.75",
        )

        # Verify in levels table
        row = await db.fetchrow(
            "SELECT * FROM levels WHERE ticker = $1 AND name = $2 AND source = $3",
            ticker,
            "5m8EMA",
            source,
        )
        assert row is not None, "MA level should be in levels table"
        assert float(row["price"]) == 6048.75
        assert row["display_name"] == "5m 8 EMA"

        # Verify NOT in trade_alerts table
        trade_alerts_count = await db.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE source = 'MA' AND ticker = $1",
            ticker,
        )
        assert trade_alerts_count == 0, "MA level should NOT be in trade_alerts table"

        # Verify NOT in level_alerts table
        level_alerts_count = await db.fetchval(
            "SELECT COUNT(*) FROM level_alerts WHERE source = 'MA' AND ticker = $1",
            ticker,
        )
        assert level_alerts_count == 0, "MA level should NOT be in level_alerts table"


class TestProximityAlertRouting:
    """
    Test that PROXIMITY alerts (unknown sources) are stored in level_alerts table.
    """

    @pytest.mark.asyncio
    async def test_unknown_source_stored_in_level_alerts_table(self, db):
        """
        Alert with unknown source should be stored in level_alerts table.
        """
        ticker = "SPX"
        source = "UNKNOWN"

        repo = AlertRepository(db)
        alert_id = await repo.store_level_alert(
            ticker=ticker,
            source=source,
            level_name="SomeLevel",
            level_price=6045.00,
            current_price=6044.00,
            distance=1.00,
            proximity_type="approaching",
            tv_alert_message="Approaching key level at 6045",
            icons="📍",
        )

        # Verify in level_alerts table
        row = await db.fetchrow(
            "SELECT * FROM level_alerts WHERE id = $1",
            alert_id,
        )
        assert row is not None, "Unknown source alert should be in level_alerts table"
        assert row["ticker"] == ticker
        assert row["source"] == source

        # Verify NOT in trade_alerts table
        trade_alerts_count = await db.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE source = 'UNKNOWN' AND ticker = $1",
            ticker,
        )
        assert trade_alerts_count == 0, "Unknown source should NOT be in trade_alerts table"

        # Verify NOT in levels table
        levels_count = await db.fetchval(
            "SELECT COUNT(*) FROM levels WHERE source = 'UNKNOWN' AND ticker = $1",
            ticker,
        )
        assert levels_count == 0, "Unknown source should NOT be in levels table"


class TestMixedAlertRouting:
    """
    Test that mixed alert types are routed to correct tables.

    This is the critical test - verifies that the refactored architecture
    routes alerts correctly without cross-contamination.
    """

    @pytest.mark.asyncio
    async def test_trade_and_context_alerts_route_to_correct_tables(self, db):
        """
        Process both TRADE and CONTEXT alerts - verify no cross-contamination.

        This test is analogous to the CSV upload routing test in CLAUDE-testing.md.
        """
        trade_ticker = "SPX"
        context_ticker = "MES"

        # 1. Store TRADE alert (REV)
        alert_repo = AlertRepository(db)
        trade_alert_id, _ = await alert_repo.store_trade_alert(
            {
                "ticker": trade_ticker,
                "source": "REV",
                "direction": "bullish",
                "price": 6050.00,
                "message": "REV|SPX|bullish|Pin Bar|6050.00",
                "icons": "📈",
            },
            "America/Los_Angeles",
        )

        # 2. Store CONTEXT alert (MA level)
        await alert_repo.store_level(
            ticker=context_ticker,
            name="5m8EMA",
            price=6048.75,
            source="MA",
            display_name="5m 8 EMA",
            tv_alert_message="MA|MES|5m8EMA|6048.75",
        )

        # 3. CRITICAL: Verify TRADE alert is ONLY in trade_alerts
        trade_in_trade_alerts = await db.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE id = $1",
            trade_alert_id,
        )
        assert trade_in_trade_alerts == 1, "TRADE alert should be in trade_alerts"

        trade_in_levels = await db.fetchval(
            "SELECT COUNT(*) FROM levels WHERE source = 'REV' AND ticker = $1",
            trade_ticker,
        )
        assert trade_in_levels == 0, "TRADE alert should NOT be in levels"

        trade_in_level_alerts = await db.fetchval(
            "SELECT COUNT(*) FROM level_alerts WHERE source = 'REV' AND ticker = $1",
            trade_ticker,
        )
        assert trade_in_level_alerts == 0, "TRADE alert should NOT be in level_alerts"

        # 4. CRITICAL: Verify CONTEXT alert is ONLY in levels
        context_in_levels = await db.fetchval(
            "SELECT COUNT(*) FROM levels WHERE source = 'MA' AND ticker = $1 AND name = '5m8EMA'",
            context_ticker,
        )
        assert context_in_levels >= 1, "CONTEXT alert should be in levels"

        context_in_trade_alerts = await db.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE source = 'MA' AND ticker = $1",
            context_ticker,
        )
        assert context_in_trade_alerts == 0, "CONTEXT alert should NOT be in trade_alerts"

        context_in_level_alerts = await db.fetchval(
            "SELECT COUNT(*) FROM level_alerts WHERE source = 'MA' AND ticker = $1",
            context_ticker,
        )
        assert context_in_level_alerts == 0, "CONTEXT alert should NOT be in level_alerts"


class TestSRZoneRouting:
    """
    Test that SUP/RES (S/R consolidation zone) alerts route to the zones table.

    SUP → zones.name = "support"
    RES → zones.name = "resistance"
    """

    @pytest.mark.asyncio
    async def test_sup_zone_stored_in_zones_table(self, db):
        """SUP alert should be stored in zones table with name='support'."""
        ticker = "MES"
        repo = AlertRepository(db)

        await repo.store_zone(
            ticker=ticker,
            zone_type="support",
            top=6880.00,
            bottom=6920.00,
            source="SUP",
            tv_alert_message="SUP|MES!|6880.00|6920.00",
        )

        # Verify in zones table
        row = await db.fetchrow(
            "SELECT * FROM zones WHERE ticker = $1 AND name = 'support'",
            ticker,
        )
        assert row is not None, "SUP alert should be in zones table"
        assert float(row["top_price"]) == 6880.00
        assert float(row["bottom_price"]) == 6920.00
        assert row["tv_alert_message"] == "SUP|MES!|6880.00|6920.00"

        # Verify NOT in trade_alerts table
        trade_count = await db.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = $1 AND tv_alert_message LIKE '%SUP%'",
            ticker,
        )
        assert trade_count == 0, "SUP alert should NOT be in trade_alerts table"

        # Verify NOT in levels table
        levels_count = await db.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = $1 AND tv_alert_message LIKE '%SUP%'",
            ticker,
        )
        assert levels_count == 0, "SUP alert should NOT be in levels table"

    @pytest.mark.asyncio
    async def test_res_zone_stored_in_zones_table(self, db):
        """RES alert should be stored in zones table with name='resistance'."""
        ticker = "MES"
        repo = AlertRepository(db)

        await repo.store_zone(
            ticker=ticker,
            zone_type="resistance",
            top=6950.00,
            bottom=6975.00,
            source="RES",
            tv_alert_message="RES|MES!|6950.00|6975.00",
        )

        # Verify in zones table
        row = await db.fetchrow(
            "SELECT * FROM zones WHERE ticker = $1 AND name = 'resistance'",
            ticker,
        )
        assert row is not None, "RES alert should be in zones table"
        assert float(row["top_price"]) == 6950.00
        assert float(row["bottom_price"]) == 6975.00
        assert row["tv_alert_message"] == "RES|MES!|6950.00|6975.00"

        # Verify NOT in trade_alerts table
        trade_count = await db.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = $1 AND tv_alert_message LIKE '%RES%'",
            ticker,
        )
        assert trade_count == 0, "RES alert should NOT be in trade_alerts table"


class TestIsContextAlertRouting:
    """
    Test the actual is_context_alert() function from _parser.py.

    This is the function that determines whether an alert is routed to
    TradeAlertService (trade) or ContextAlertService (context).
    Tests the real function, not a mirrored copy.
    """

    def test_all_trade_sources_are_not_context(self):
        """All trade alert sources must return False from is_context_alert."""
        from services.alerts._parser import is_context_alert

        trade_messages = [
            "FVGREV|SPX|bearish|6030.00|Supply Zone|6025|6010|6030|2026-02-07T08:24:00",
            "FVGCBO|2606101600|MNQ1!|bearish|28367.75|2606101600|28469.75|28493.5|16:05|1H|5|{}",
            "BBREV_CROSS|MNQ|bullish|BB %B crossover|24200",
            "PWR|MES|bullish|Power move|6050.00",
        ]
        for msg in trade_messages:
            source = msg.split("|")[0]
            assert is_context_alert(msg) is False, f"{source} should NOT be a context alert"

    def test_context_sources_are_context(self):
        """Context alert sources must return True from is_context_alert."""
        from services.alerts._parser import is_context_alert

        context_messages = [
            "MA|MES|5m8EMA|6048.75",
            "KDL|SPX|prior_rth_high|6100.00",
            "SUP|MES!|6880.00|6920.00",
            "RES|MES!|6950.00|6975.00",
        ]
        for msg in context_messages:
            source = msg.split("|")[0]
            assert is_context_alert(msg) is True, f"{source} should be a context alert"


class TestServiceConsistency:
    """
    Meta-tests to verify service consistency with documented alert sources.

    Note: We inline the expected values rather than importing from apps/shared
    because tests run from apps/api/ and don't have apps/shared in path.
    This also makes tests more explicit about what they expect.
    """

    # Expected alert sources per service (must match docstrings)
    EXPECTED_TRADE_SOURCES = {"FVGREV", "BBREV", "PWR"}
    EXPECTED_CONTEXT_SOURCES = {
        "KDL",
        "VPL",
        "FVGNEW",
        "FVGFILL",
        "SUP",
        "RES",
        "MA",
        "RVW",
        "2DVW",
        "PRICE",
    }

    def test_trade_alert_service_handles_documented_sources(self):
        """
        TradeAlertService docstring should list all TRADE alert sources.

        If this test fails, update either:
        - TradeAlertService docstring, or
        - EXPECTED_TRADE_SOURCES in this test (if source was added/removed)
        """
        from services.alerts import TradeAlertService

        docstring = TradeAlertService.__doc__ or ""
        for source in self.EXPECTED_TRADE_SOURCES:
            assert source in docstring, (
                f"TradeAlertService docstring should mention source '{source}'"
            )

    def test_context_alert_service_handles_documented_sources(self):
        """
        ContextAlertService docstring should list all CONTEXT alert sources.

        If this test fails, update either:
        - ContextAlertService docstring, or
        - EXPECTED_CONTEXT_SOURCES in this test (if source was added/removed)
        """
        from services.alerts import ContextAlertService

        docstring = ContextAlertService.__doc__ or ""
        for source in self.EXPECTED_CONTEXT_SOURCES:
            assert source in docstring, (
                f"ContextAlertService docstring should mention source '{source}'"
            )
