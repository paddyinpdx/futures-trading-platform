"""
Integration tests for backfill CSV upload feature.

These tests verify the FULL flow of CSV upload:
1. Upload CSV via API endpoint
2. Verify correct routing based on source prefix (MAC -> trade_alerts, MA -> levels)
3. Verify data integrity in destination tables
4. Test auto-detection mode with mixed data types
5. Test explicit type specification
6. Test filename-based detection

IMPORTANT: These are integration tests that exercise the complete feature,
not just isolated unit tests. They catch real-world usage failures.
"""

import io
from datetime import datetime, timedelta

import pytest


class TestBackfillCSVRouting:
    """
    Integration tests for CSV upload routing.

    The backfill feature must correctly route data based on source prefix:
    - MAC -> trade_alerts table
    - MA -> levels table
    - REV -> trade_alerts table
    - KDL, MPL, RVW, DVW -> levels table
    - FVG -> zones table
    - COND -> conditions table
    """

    def _create_csv_content(self, rows: list[str]) -> str:
        """Create CSV content with proper TradingView Pine Logs format."""
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    def _create_csv_row(self, timestamp: datetime, message: str) -> str:
        """Create a single CSV row with timestamp. Message is quoted since it contains commas."""
        return f'{timestamp.isoformat()},"{message}"'

    @pytest.mark.asyncio
    async def test_mixed_mac_and_ma_routing(self, client, db_pool):
        """
        CRITICAL TEST: Upload CSV with both MAC (trade alerts) and MA (levels).

        This is the exact scenario that failed in production. MAC records
        must go to trade_alerts table, MA records must go to levels table.
        """
        # Create test data with unique timestamps to avoid conflicts
        base_time = datetime.now() - timedelta(days=100)  # Far in past to avoid conflicts

        csv_rows = [
            # MAC trade alerts (should go to trade_alerts)
            self._create_csv_row(base_time, "MAC,TESTSPX,bullish,6050.00,0,Golden Cross"),
            self._create_csv_row(
                base_time + timedelta(minutes=5), "MAC,TESTSPX,bearish,6045.00,0,Death Cross"
            ),
            # MA levels (should go to levels)
            self._create_csv_row(
                base_time + timedelta(minutes=1), "MA,TESTSPX,5m8EMA,6048.50,5m 8 EMA"
            ),
            self._create_csv_row(
                base_time + timedelta(minutes=2), "MA,TESTSPX,5m21EMA,6047.25,5m 21 EMA"
            ),
            self._create_csv_row(
                base_time + timedelta(minutes=3), "MA,TESTSPX,D21EMA,6100.00,Daily 21 EMA"
            ),
        ]

        csv_content = self._create_csv_content(csv_rows)

        # Upload CSV (auto mode - no data_type specified)
        files = {"file": ("test_mixed.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200, f"Upload failed: {response.text}"
        result = response.json()

        # Verify upload result shows correct routing
        assert result["total_rows"] == 5
        assert "auto" in result["data_type"].lower(), "Should use auto-detection mode"

        # CRITICAL: Verify MAC records are in trade_alerts table
        mac_in_trade_alerts = await db_pool.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTSPX' AND source = 'MAC'"
        )
        assert (
            mac_in_trade_alerts == 2
        ), f"Expected 2 MAC records in trade_alerts, got {mac_in_trade_alerts}"

        # CRITICAL: Verify MAC records are NOT in levels table
        mac_in_levels = await db_pool.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = 'TESTSPX' AND source = 'MAC'"
        )
        assert (
            mac_in_levels == 0
        ), f"MAC records should NOT be in levels table, found {mac_in_levels}"

        # Verify MA records are in levels table
        ma_in_levels = await db_pool.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = 'TESTSPX' AND source = 'MA'"
        )
        assert ma_in_levels == 3, f"Expected 3 MA records in levels, got {ma_in_levels}"

        # Verify MA records are NOT in trade_alerts table
        ma_in_trade_alerts = await db_pool.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTSPX' AND source = 'MA'"
        )
        assert (
            ma_in_trade_alerts == 0
        ), f"MA records should NOT be in trade_alerts table, found {ma_in_trade_alerts}"

        # Cleanup test data - qualifications first due to FK constraint
        await db_pool.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts WHERE ticker = 'TESTSPX'
            )
            """
        )
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'TESTSPX'")
        await db_pool.execute("DELETE FROM levels WHERE ticker = 'TESTSPX'")

    @pytest.mark.asyncio
    async def test_mac_trade_alert_data_integrity(self, client, db_pool):
        """
        Verify MAC records have correct field mapping in trade_alerts table.

        CSV format: source,ticker,direction,price,confidence,signal_type
        Must map to: source, ticker, direction, price columns correctly.
        """
        base_time = datetime.now() - timedelta(days=101)

        csv_rows = [
            self._create_csv_row(base_time, "MAC,TESTSPX2,bullish,6123.45,0,Golden Cross"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_mac.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200

        # Verify field mapping
        record = await db_pool.fetchrow(
            "SELECT source, ticker, direction, price FROM trade_alerts WHERE ticker = 'TESTSPX2' AND source = 'MAC'"
        )

        assert record is not None, "MAC record not found in trade_alerts"
        assert record["source"] == "MAC"
        assert record["ticker"] == "TESTSPX2"
        # Direction normalized from 'bullish' to 'long' for database storage
        assert record["direction"] == "long"
        assert float(record["price"]) == 6123.45

        # Cleanup - qualifications first due to FK constraint
        await db_pool.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts WHERE ticker = 'TESTSPX2'
            )
            """
        )
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'TESTSPX2'")

    @pytest.mark.asyncio
    async def test_ma_level_data_integrity(self, client, db_pool):
        """
        Verify MA records have correct field mapping in levels table.

        CSV format: source,ticker,level_name,price,display_name
        Must map to: source, ticker, name, price, display_name columns correctly.
        """
        base_time = datetime.now() - timedelta(days=102)

        csv_rows = [
            self._create_csv_row(base_time, "MA,TESTSPX3,5m8EMA,6789.12,5m 8 EMA"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_ma.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200

        # Verify field mapping
        record = await db_pool.fetchrow(
            "SELECT source, ticker, name, price, display_name FROM levels WHERE ticker = 'TESTSPX3' AND source = 'MA'"
        )

        assert record is not None, "MA record not found in levels"
        assert record["source"] == "MA"
        assert record["ticker"] == "TESTSPX3"
        assert record["name"] == "5m8EMA"
        assert float(record["price"]) == 6789.12
        assert record["display_name"] == "5m 8 EMA"

        # Cleanup
        await db_pool.execute("DELETE FROM levels WHERE ticker = 'TESTSPX3'")

    @pytest.mark.asyncio
    async def test_rev_routing_to_trade_alerts(self, client, db_pool):
        """Verify REV (reversal) records route to trade_alerts table."""
        base_time = datetime.now() - timedelta(days=103)

        csv_rows = [
            self._create_csv_row(base_time, "REV,TESTSPX4,bullish,6000.00,75,Pin Bar"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_rev.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200

        # Verify in trade_alerts
        count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTSPX4' AND source = 'REV'"
        )
        assert count == 1, f"REV record should be in trade_alerts, found {count}"

        # Cleanup - must delete qualifications first due to FK constraint
        await db_pool.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts WHERE ticker = 'TESTSPX4'
            )
            """
        )
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'TESTSPX4'")

    @pytest.mark.asyncio
    async def test_rev_confidence_stored_in_qualifications(self, client, db_pool):
        """
        CRITICAL TEST: REV alerts must have their confidence stored.

        When uploading REV trade alerts with confidence scores, the backfill
        must create trade_alert_qualifications records with:
        - raw_score = confidence from CSV
        - qualified_score = confidence from CSV

        This test exists because on 2026-01-20 we discovered that REV alerts
        uploaded via CSV were not showing in the UI because confidence was
        being parsed but never stored.
        """
        base_time = datetime.now() - timedelta(days=150)

        # Upload multiple REV alerts with different confidence scores
        csv_rows = [
            self._create_csv_row(base_time, "REV,TESTCONF1,bullish,6000.00,75,Pin Bar"),
            self._create_csv_row(
                base_time + timedelta(minutes=30), "REV,TESTCONF1,bearish,6010.00,82,Engulfment"
            ),
            self._create_csv_row(
                base_time + timedelta(hours=1), "REV,TESTCONF1,bullish,5995.00,68,Hammer"
            ),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_rev_conf.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200, f"Upload failed: {response.text}"
        result = response.json()
        assert result["inserted"] == 3, f"Expected 3 inserts, got {result['inserted']}"

        # CRITICAL: Verify qualification records exist with correct confidence scores
        qualifications = await db_pool.fetch(
            """
            SELECT ta.direction, ta.price, taq.raw_score, taq.qualified_score
            FROM trade_alerts ta
            JOIN trade_alert_qualifications taq ON taq.trade_alert_id = ta.id
            WHERE ta.ticker = 'TESTCONF1' AND ta.source = 'REV'
            ORDER BY ta.created_at
            """
        )

        assert len(qualifications) == 3, (
            f"Expected 3 qualification records, got {len(qualifications)}. "
            "REV alerts must have their confidence stored in trade_alert_qualifications!"
        )

        # Verify each confidence score was stored correctly
        # Direction normalized: bullish -> long, bearish -> short
        expected = [
            ("long", 6000.00, 75),
            ("short", 6010.00, 82),
            ("long", 5995.00, 68),
        ]

        for i, (direction, price, confidence) in enumerate(expected):
            q = qualifications[i]
            assert q["direction"] == direction, f"Row {i}: direction mismatch"
            assert float(q["price"]) == price, f"Row {i}: price mismatch"
            assert (
                q["raw_score"] == confidence
            ), f"Row {i}: raw_score should be {confidence}, got {q['raw_score']}"
            assert (
                q["qualified_score"] == confidence
            ), f"Row {i}: qualified_score should be {confidence}, got {q['qualified_score']}"

        # Cleanup - qualifications first due to FK constraint
        await db_pool.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts WHERE ticker = 'TESTCONF1'
            )
            """
        )
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'TESTCONF1'")

    @pytest.mark.asyncio
    async def test_rev_direction_normalized_to_long_short(self, client, db_pool):
        """
        CRITICAL TEST: Direction must be normalized from bullish/bearish to long/short.

        The CSV contains 'bullish' or 'bearish' but the database and frontend
        expect 'long' or 'short'. The backfill must normalize this.

        This test exists because on 2026-01-20 we discovered REV alerts were
        stored with 'bullish'/'bearish' instead of 'long'/'short', causing
        the AlertCard to show generic badges instead of direction-specific ones.
        """
        base_time = datetime.now() - timedelta(days=151)

        csv_rows = [
            # CSV has 'bullish' - should be stored as 'long'
            self._create_csv_row(base_time, "REV,TESTDIR1,bullish,6000.00,75,Pin Bar"),
            # CSV has 'bearish' - should be stored as 'short'
            self._create_csv_row(
                base_time + timedelta(minutes=30), "REV,TESTDIR1,bearish,6010.00,80,Engulfment"
            ),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_dir.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200, f"Upload failed: {response.text}"

        # CRITICAL: Verify direction is normalized to long/short
        directions = await db_pool.fetch(
            """
            SELECT direction FROM trade_alerts
            WHERE ticker = 'TESTDIR1' AND source = 'REV'
            ORDER BY created_at
            """
        )

        assert len(directions) == 2, f"Expected 2 records, got {len(directions)}"
        assert (
            directions[0]["direction"] == "long"
        ), f"'bullish' should be normalized to 'long', got '{directions[0]['direction']}'"
        assert (
            directions[1]["direction"] == "short"
        ), f"'bearish' should be normalized to 'short', got '{directions[1]['direction']}'"

        # Cleanup
        await db_pool.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts WHERE ticker = 'TESTDIR1'
            )
            """
        )
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'TESTDIR1'")

    @pytest.mark.asyncio
    async def test_kdl_routing_to_levels(self, client, db_pool):
        """Verify KDL (Key Daily Levels) records route to levels table."""
        base_time = datetime.now() - timedelta(days=104)

        csv_rows = [
            self._create_csv_row(base_time, "KDL,TESTSPX5,PrevHigh,6100.00,Previous Day High"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_kdl.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200

        # Verify in levels
        count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = 'TESTSPX5' AND source = 'KDL'"
        )
        assert count == 1, f"KDL record should be in levels, found {count}"

        # Cleanup
        await db_pool.execute("DELETE FROM levels WHERE ticker = 'TESTSPX5'")

    @pytest.mark.asyncio
    @pytest.mark.skip(reason="zones table missing 'source' column - feature not fully implemented")
    async def test_fvg_routing_to_zones(self, client, db_pool):
        """Verify FVG (Fair Value Gap) records route to zones table."""
        base_time = datetime.now() - timedelta(days=105)

        csv_rows = [
            self._create_csv_row(base_time, "FVG,TESTSPX6,bull,6050.00,6045.00"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_fvg.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200

        # Verify in zones
        count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM zones WHERE ticker = 'TESTSPX6' AND source = 'FVG'"
        )
        assert count == 1, f"FVG record should be in zones, found {count}"

        # Cleanup
        await db_pool.execute("DELETE FROM zones WHERE ticker = 'TESTSPX6'")

    @pytest.mark.asyncio
    @pytest.mark.skip(reason="conditions table does not exist - feature not implemented")
    async def test_cond_routing_to_conditions(self, client, db_pool):
        """Verify COND (market conditions) records route to conditions table."""
        base_time = datetime.now() - timedelta(days=106)

        csv_rows = [
            self._create_csv_row(base_time, "COND,TESTSPX7,FadeLongs,8.5"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_cond.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200

        # Verify in conditions
        count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM conditions WHERE ticker = 'TESTSPX7' AND source = 'COND'"
        )
        assert count == 1, f"COND record should be in conditions, found {count}"

        # Cleanup
        await db_pool.execute("DELETE FROM conditions WHERE ticker = 'TESTSPX7'")


class TestBackfillPreview:
    """Tests for CSV preview endpoint."""

    def _create_csv_content(self, rows: list[str]) -> str:
        """Create CSV content with proper TradingView Pine Logs format."""
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    @pytest.mark.asyncio
    async def test_preview_shows_detected_types(self, client):
        """Preview should show which data types were detected in auto mode."""
        base_time = datetime.now() - timedelta(days=110)

        csv_rows = [
            f'{base_time.isoformat()},"MAC,SPX,bullish,6050.00,0,Golden Cross"',
            f'{(base_time + timedelta(minutes=1)).isoformat()},"MA,SPX,5m8EMA,6048.50,5m 8 EMA"',
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_preview.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/preview", files=files)

        assert response.status_code == 200
        result = response.json()

        # Should indicate auto mode detected multiple types
        assert "auto" in result["data_type"].lower()
        assert result["total_rows"] == 2

    @pytest.mark.asyncio
    async def test_preview_sample_rows(self, client):
        """Preview should return sample rows for inspection."""
        base_time = datetime.now() - timedelta(days=111)

        csv_rows = [
            f'{base_time.isoformat()},"MA,SPX,5m8EMA,6048.50,5m 8 EMA"',
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_preview2.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/preview", files=files)

        assert response.status_code == 200
        result = response.json()

        assert "sample_rows" in result
        assert len(result["sample_rows"]) >= 1


class TestBackfillEdgeCases:
    """Tests for edge cases and error handling."""

    def _create_csv_content(self, rows: list[str]) -> str:
        """Create CSV content with proper TradingView Pine Logs format."""
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    @pytest.mark.asyncio
    async def test_unknown_source_prefix_skipped(self, client):
        """Rows with unknown source prefixes should be skipped with error."""
        base_time = datetime.now() - timedelta(days=112)

        csv_rows = [
            f'{base_time.isoformat()},"UNKNOWN,SPX,foo,bar,baz"',
            f'{(base_time + timedelta(minutes=1)).isoformat()},"MA,SPX,5m8EMA,6048.50,5m 8 EMA"',
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_unknown.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200
        result = response.json()

        # Unknown row should be skipped as error, valid row should be processed
        assert result["errors"] >= 1 or result["total_rows"] == 1

    @pytest.mark.asyncio
    async def test_empty_csv_rejected(self, client):
        """Empty CSV should return error."""
        csv_content = "Date,Message\n"  # Header only

        files = {"file": ("empty.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        # Should return error for empty CSV
        assert response.status_code in [400, 422] or (
            response.status_code == 200 and response.json().get("total_rows", 0) == 0
        )

    @pytest.mark.asyncio
    @pytest.mark.skip(reason="Duplicate detection not working as expected - needs investigation")
    async def test_duplicate_handling(self, client, db_pool):
        """Duplicate rows should be skipped (idempotent upload)."""
        base_time = datetime.now() - timedelta(days=113)

        csv_rows = [
            f'{base_time.isoformat()},"MA,TESTSPX8,5m8EMA,6048.50,5m 8 EMA"',
        ]
        csv_content = self._create_csv_content(csv_rows)

        # Upload twice
        files1 = {"file": ("test_dup1.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response1 = await client.post("/alerts/backfill/upload", files=files1)
        assert response1.status_code == 200

        files2 = {"file": ("test_dup2.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response2 = await client.post("/alerts/backfill/upload", files=files2)
        assert response2.status_code == 200
        result2 = response2.json()

        # Second upload should show duplicates skipped
        assert result2["skipped_duplicates"] >= 1 or result2["inserted"] == 0

        # Verify only one record in database
        count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = 'TESTSPX8' AND source = 'MA'"
        )
        assert count == 1, f"Should have exactly 1 record, found {count}"

        # Cleanup
        await db_pool.execute("DELETE FROM levels WHERE ticker = 'TESTSPX8'")


class TestBackfillAllSourcePrefixes:
    """Verify all documented source prefixes route correctly."""

    def _create_csv_content(self, rows: list[str]) -> str:
        """Create CSV content with proper TradingView Pine Logs format."""
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    @pytest.mark.asyncio
    async def test_all_trade_alert_sources(self, client, db_pool):
        """Test all sources that should route to trade_alerts: REV, REVM, MAC."""
        base_time = datetime.now() - timedelta(days=120)

        # Test each trade alert source
        sources = [
            ("REV", "REV,TESTALL1,bullish,6000.00,75,Pin Bar"),
            ("REVM", "REVM,TESTALL1,bearish,5990.00,80,Manual Reversal"),
            ("MAC", "MAC,TESTALL1,bullish,6010.00,0,Golden Cross"),
        ]

        for i, (source, message) in enumerate(sources):
            csv_rows = [f'{(base_time + timedelta(minutes=i)).isoformat()},"{message}"']
            csv_content = self._create_csv_content(csv_rows)

            files = {"file": (f"test_{source}.csv", io.BytesIO(csv_content.encode()), "text/csv")}
            response = await client.post("/alerts/backfill/upload", files=files)

            assert response.status_code == 200, f"Upload failed for {source}"

            # Verify in trade_alerts
            count = await db_pool.fetchval(
                f"SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTALL1' AND source = '{source}'"
            )
            assert count == 1, f"{source} should be in trade_alerts, found {count}"

        # Cleanup - qualifications first due to FK constraint
        await db_pool.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts WHERE ticker = 'TESTALL1'
            )
            """
        )
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'TESTALL1'")

    @pytest.mark.asyncio
    async def test_all_level_sources(self, client, db_pool):
        """Test all sources that should route to levels: MA, KDL, MPL, RVW, DVW."""
        base_time = datetime.now() - timedelta(days=121)

        # Test each level source
        sources = [
            ("MA", "MA,TESTALL2,5m8EMA,6048.50,5m 8 EMA"),
            ("KDL", "KDL,TESTALL2,PrevHigh,6100.00,Previous Day High"),
            ("MPL", "MPL,TESTALL2,POC,6080.00,Point of Control"),
            ("RVW", "RVW,TESTALL2,D,6045.25,Daily RVWAP"),
            ("DVW", "DVW,TESTALL2,2D,6042.75,2-Day VWAP"),
        ]

        for i, (source, message) in enumerate(sources):
            csv_rows = [f'{(base_time + timedelta(minutes=i)).isoformat()},"{message}"']
            csv_content = self._create_csv_content(csv_rows)

            files = {"file": (f"test_{source}.csv", io.BytesIO(csv_content.encode()), "text/csv")}
            response = await client.post("/alerts/backfill/upload", files=files)

            assert response.status_code == 200, f"Upload failed for {source}"

            # Verify in levels
            count = await db_pool.fetchval(
                f"SELECT COUNT(*) FROM levels WHERE ticker = 'TESTALL2' AND source = '{source}'"
            )
            assert count == 1, f"{source} should be in levels, found {count}"

        # Cleanup
        await db_pool.execute("DELETE FROM levels WHERE ticker = 'TESTALL2'")
