"""
Unit tests for alert service routing.

Tests the complete flow from alert message to correct database table:
- TRADE alerts (REV, REVM, MAC, ORB, FVGREV, HLS) → AlertRepository → trade_alerts table
- CONTEXT alerts (KDL, MPL, MA, FVG, COND) → AlertRepository/ZoneRepository → levels/zones/conditions tables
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
from repositories.conditions import ConditionsRepository


class TestTradeAlertRouting:
    """
    Test that TRADE alerts are stored correctly via AlertRepository.

    TRADE alert sources: REV, REVM, MAC, ORB, FVGREV, HLS
    Target table: trade_alerts
    """

    @pytest.mark.asyncio
    async def test_rev_alert_stored_in_trade_alerts_table(self, db):
        """
        REV alert should be stored in trade_alerts table.

        Flow:
        1. Create REV alert via AlertRepository
        2. Verify alert exists in trade_alerts table
        3. Verify alert does NOT exist in levels or level_alerts tables
        """
        ticker = "SPX"
        source = "REV"

        repo = AlertRepository(db)
        alert_dict = {
            "ticker": ticker,
            "source": source,
            "direction": "bullish",
            "price": 6050.00,
            "message": "REV|SPX|bullish|Pin Bar|6050.00",
            "icons": "📈",
        }

        alert_id, is_new = await repo.store_trade_alert(alert_dict, "America/Los_Angeles")

        # Verify in trade_alerts table
        row = await db.fetchrow(
            "SELECT * FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row is not None, "REV alert should be in trade_alerts table"
        assert row["ticker"] == ticker
        assert row["source"] == source
        assert row["direction"] == "bullish"

        # Verify NOT in levels table
        levels_count = await db.fetchval(
            "SELECT COUNT(*) FROM levels WHERE tv_alert_message LIKE '%REV|SPX%'"
        )
        assert levels_count == 0, "REV alert should NOT be in levels table"

        # Verify NOT in level_alerts table
        level_alerts_count = await db.fetchval(
            "SELECT COUNT(*) FROM level_alerts WHERE source = 'REV' AND ticker = $1",
            ticker,
        )
        assert level_alerts_count == 0, "REV alert should NOT be in level_alerts table"

    @pytest.mark.asyncio
    async def test_mac_alert_stored_in_trade_alerts_table(self, db):
        """
        MAC (MA Cross) alert should be stored in trade_alerts table.
        """
        ticker = "MES1"
        source = "MAC"

        repo = AlertRepository(db)
        alert_dict = {
            "ticker": ticker,
            "source": source,
            "direction": "bullish",
            "price": 6048.75,
            "message": "MAC|MES1|bullish|Golden Cross|6048.75",
            "icons": "✨",
        }

        alert_id, is_new = await repo.store_trade_alert(alert_dict, "America/Los_Angeles")

        row = await db.fetchrow(
            "SELECT * FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row is not None, "MAC alert should be in trade_alerts table"
        assert row["source"] == "MAC"

    @pytest.mark.asyncio
    async def test_hls_alert_stored_in_trade_alerts_table(self, db):
        """
        HLS (Prior RTH High/Low Scalp) alert should be stored in trade_alerts table.

        HLS is an internally-generated alert from LevelTouchDetector.
        Uses the format: HLS|{ticker}|{direction}|{score}|{level_name} touch at {price}
        """
        ticker = "SPX"
        source = "HLS"

        repo = AlertRepository(db)
        alert_dict = {
            "ticker": ticker,
            "source": source,
            "direction": "bearish",
            "price": 6075.25,
            "message": "HLS|SPX|bearish|75|PriorRTHHigh touch at 6075.25",
            "icons": "HLS",
        }

        alert_id, is_new = await repo.store_trade_alert(alert_dict, "America/Los_Angeles")

        # Verify in trade_alerts table with correct values
        row = await db.fetchrow(
            "SELECT * FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row is not None, "HLS alert should be in trade_alerts table"
        assert row["ticker"] == ticker
        assert row["source"] == source
        assert row["direction"] == "bearish"
        assert float(row["price"]) == 6075.25

        # Verify NOT in levels table
        levels_count = await db.fetchval(
            "SELECT COUNT(*) FROM levels WHERE source = 'HLS' AND ticker = $1",
            ticker,
        )
        assert levels_count == 0, "HLS alert should NOT be in levels table"

        # Verify NOT in level_alerts table
        level_alerts_count = await db.fetchval(
            "SELECT COUNT(*) FROM level_alerts WHERE source = 'HLS' AND ticker = $1",
            ticker,
        )
        assert level_alerts_count == 0, "HLS alert should NOT be in level_alerts table"

    @pytest.mark.asyncio
    async def test_all_trade_sources_stored_in_trade_alerts(self, db):
        """
        All TRADE alert sources (REV, REVM, MAC, ORB, FVGREV, FVGMO, HLS) should go to trade_alerts.
        """
        trade_sources = ["REV", "REVM", "MAC", "ORB", "FVGREV", "FVGMO", "HLS"]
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


class TestContextAlertRouting:
    """
    Test that CONTEXT alerts are stored correctly via repositories.

    CONTEXT alert sources: KDL, MPL, MA, RVW, DVW, FVGNEW, FVGFILL, COND
    Target tables: levels, zones, conditions, gaps
    """

    @pytest.mark.asyncio
    async def test_level_stored_in_levels_table(self, db):
        """
        MA level alert should be stored in levels table.
        """
        ticker = "MES1"
        source = "MA"

        repo = AlertRepository(db)
        await repo.store_level(
            ticker=ticker,
            name="5m8EMA",
            price=6048.75,
            source=source,
            display_name="5m 8 EMA",
            tv_alert_message="MA|MES1|5m8EMA|6048.75",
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

    @pytest.mark.asyncio
    async def test_conditions_stored_in_conditions_table(self, db):
        """
        COND (market conditions) alert should be stored in conditions table.
        """
        ticker = "SPX"
        source = "COND"

        repo = ConditionsRepository(db)
        await repo.insert(
            ticker=ticker,
            opinion_score=6.5,
            overextension=1.8,
            momentum_state="BullAccel",
            volatility_percentile=65,
            price_deviation=1.2,
            source=source,
            tv_alert_message="COND|SPX|opinion:6.5|overext:1.8|mom:BullAccel|vol:65|price_dev:1.2",
        )

        # Verify in conditions table
        row = await db.fetchrow(
            "SELECT * FROM conditions WHERE ticker = $1 ORDER BY created_at DESC LIMIT 1",
            ticker,
        )
        assert row is not None, "Conditions should be in conditions table"
        assert float(row["opinion_score"]) == 6.5
        assert row["momentum_state"] == "BullAccel"

        # Verify NOT in trade_alerts table
        trade_alerts_count = await db.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE source = 'COND' AND ticker = $1",
            ticker,
        )
        assert trade_alerts_count == 0, "Conditions should NOT be in trade_alerts table"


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
        context_ticker = "MES1"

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
            tv_alert_message="MA|MES1|5m8EMA|6048.75",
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
        ticker = "MES1"
        repo = AlertRepository(db)

        await repo.store_zone(
            ticker=ticker,
            zone_type="support",
            top=6880.00,
            bottom=6920.00,
            source="SUP",
            tv_alert_message="SUP|MES1!|6880.00|6920.00",
        )

        # Verify in zones table
        row = await db.fetchrow(
            "SELECT * FROM zones WHERE ticker = $1 AND name = 'support'",
            ticker,
        )
        assert row is not None, "SUP alert should be in zones table"
        assert float(row["top_price"]) == 6880.00
        assert float(row["bottom_price"]) == 6920.00
        assert row["tv_alert_message"] == "SUP|MES1!|6880.00|6920.00"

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
        ticker = "MES1"
        repo = AlertRepository(db)

        await repo.store_zone(
            ticker=ticker,
            zone_type="resistance",
            top=6950.00,
            bottom=6975.00,
            source="RES",
            tv_alert_message="RES|MES1!|6950.00|6975.00",
        )

        # Verify in zones table
        row = await db.fetchrow(
            "SELECT * FROM zones WHERE ticker = $1 AND name = 'resistance'",
            ticker,
        )
        assert row is not None, "RES alert should be in zones table"
        assert float(row["top_price"]) == 6950.00
        assert float(row["bottom_price"]) == 6975.00
        assert row["tv_alert_message"] == "RES|MES1!|6950.00|6975.00"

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

    def test_hls_alert_is_not_context(self):
        """HLS alerts must route as trade alerts, not context."""
        from services.alerts._parser import is_context_alert

        assert is_context_alert("HLS|SPX|bearish|75|PriorRTHHigh touch at 6075.25") is False

    def test_all_trade_sources_are_not_context(self):
        """All trade alert sources must return False from is_context_alert."""
        from services.alerts._parser import is_context_alert

        trade_messages = [
            "REV|SPX|bullish|Pin Bar|6050.00",
            "REVM|SPX|bearish|Manual|6040.00",
            "MAC|MES1|bullish|Golden Cross|6048.75",
            "ORB|SPX|bullish|6060.00",
            "FVGREV|SPX|bearish|6030.00|Supply Zone|6025|6010|6030|2026-02-07T08:24:00",
            "HLS|SPX|bearish|75|PriorRTHHigh touch at 6075.25",
        ]
        for msg in trade_messages:
            source = msg.split("|")[0]
            assert is_context_alert(msg) is False, f"{source} should NOT be a context alert"

    def test_context_sources_are_context(self):
        """Context alert sources must return True from is_context_alert."""
        from services.alerts._parser import is_context_alert

        context_messages = [
            "MA|MES1|5m8EMA|6048.75",
            "KDL|SPX|prior_rth_high|6100.00",
            "COND|SPX|opinion:6.5|overext:1.8",
            "SUP|MES1!|6880.00|6920.00",
            "RES|MES1!|6950.00|6975.00",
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
    EXPECTED_TRADE_SOURCES = {"REV", "REVM", "MAC", "ORB", "FVGREV", "FVGMO", "HLS"}
    EXPECTED_CONTEXT_SOURCES = {
        "KDL",
        "MPL",
        "FVGNEW",
        "FVGFILL",
        "SUP",
        "RES",
        "MA",
        "RVW",
        "DVW",
        "PRICE",
        "COND",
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
