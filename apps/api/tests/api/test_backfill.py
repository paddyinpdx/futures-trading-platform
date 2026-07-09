"""
Integration tests for backfill CSV upload feature.

These tests verify the FULL flow of CSV upload:
1. Upload CSV via API endpoint
2. Verify correct routing based on source prefix (FVGREV -> trade_alerts, MA -> levels)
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
    - FVGREV -> trade_alerts table
    - MA -> levels table
    - FVGREV -> trade_alerts table
    - KDL, VPL, RVW, 2DVW -> levels table
    - FVG -> zones table
    """

    def _create_csv_content(self, rows: list[str]) -> str:
        """Create CSV content with proper TradingView Pine Logs format."""
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    def _create_csv_row(self, timestamp: datetime, message: str) -> str:
        """Create a single CSV row with timestamp. Message is quoted since it contains commas.

        New format: timestamp is embedded as first field in Message (Pine Script time_close).
        Date column is ignored - timestamp comes from Message.
        """
        # Include timestamp as first field in the message (new format)
        ts_iso = timestamp.strftime("%Y-%m-%dT%H:%M:%S")
        return f'{ts_iso},"{ts_iso},{message}"'

    @pytest.mark.asyncio
    async def test_mixed_mac_and_ma_routing(self, client, db_pool):
        """
        CRITICAL TEST: Upload CSV with both FVGREV (trade alerts) and MA (levels).

        This is the exact scenario that failed in production. FVGREV records
        must go to trade_alerts table, MA records must go to levels table.
        """
        # Create test data with unique timestamps to avoid conflicts
        base_time = datetime.now() - timedelta(days=100)  # Far in past to avoid conflicts

        csv_rows = [
            # FVGREV trade alerts (should go to trade_alerts)
            self._create_csv_row(
                base_time, "FVGREV,TESTSPX,bullish,6050.00,75,Demand zone reversal"
            ),
            self._create_csv_row(
                base_time + timedelta(minutes=5),
                "FVGREV,TESTSPX,bearish,6045.00,80,Supply zone reversal",
            ),
            # MA levels (should go to levels)
            self._create_csv_row(base_time + timedelta(minutes=1), "MA|TESTSPX|5m8EMA|6048.50"),
            self._create_csv_row(base_time + timedelta(minutes=2), "MA|TESTSPX|5m21EMA|6047.25"),
            self._create_csv_row(base_time + timedelta(minutes=3), "MA|TESTSPX|D21EMA|6100.00|5"),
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

        # CRITICAL: Verify FVGREV records are in trade_alerts table
        mac_in_trade_alerts = await db_pool.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTSPX' AND source = 'FVGREV'"
        )
        assert mac_in_trade_alerts == 2, (
            f"Expected 2 FVGREV records in trade_alerts, got {mac_in_trade_alerts}"
        )

        # CRITICAL: Verify FVGREV records are NOT in levels table
        mac_in_levels = await db_pool.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = 'TESTSPX' AND source = 'FVGREV'"
        )
        assert mac_in_levels == 0, (
            f"FVGREV records should NOT be in levels table, found {mac_in_levels}"
        )

        # Verify MA records are in levels table
        ma_in_levels = await db_pool.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = 'TESTSPX' AND source = 'MA'"
        )
        assert ma_in_levels == 3, f"Expected 3 MA records in levels, got {ma_in_levels}"

        # Verify MA records are NOT in trade_alerts table
        ma_in_trade_alerts = await db_pool.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTSPX' AND source = 'MA'"
        )
        assert ma_in_trade_alerts == 0, (
            f"MA records should NOT be in trade_alerts table, found {ma_in_trade_alerts}"
        )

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
        Verify FVGREV records have correct field mapping in trade_alerts table.

        CSV format: source,ticker,direction,price,confidence,signal_type
        Must map to: source, ticker, direction, price columns correctly.
        """
        base_time = datetime.now() - timedelta(days=101)

        csv_rows = [
            self._create_csv_row(
                base_time, "FVGREV,TESTSPX2,bullish,6123.45,75,Demand zone reversal"
            ),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_mac.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200

        # Verify field mapping
        record = await db_pool.fetchrow(
            "SELECT source, ticker, bias, price FROM trade_alerts WHERE ticker = 'TESTSPX2' AND source = 'FVGREV'"
        )

        assert record is not None, "FVGREV record not found in trade_alerts"
        assert record["source"] == "FVGREV"
        assert record["ticker"] == "TESTSPX2"
        # Trade alerts use bullish/bearish (NOT long/short)
        assert record["bias"] == "bullish"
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

        CSV carries the webhook payload: MA|ticker|level_name|price[|chartTF].
        The display_name comes from the shared parser's MA_DISPLAY_NAMES, not the CSV.
        """
        base_time = datetime.now() - timedelta(days=102)

        csv_rows = [
            self._create_csv_row(base_time, "MA|TESTSPX3|5m8EMA|6789.12"),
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
        """Verify FVGREV records route to trade_alerts table."""
        base_time = datetime.now() - timedelta(days=103)

        csv_rows = [
            self._create_csv_row(
                base_time, "FVGREV,TESTSPX4,bullish,6000.00,75,Demand zone reversal"
            ),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_rev.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200

        # Verify in trade_alerts
        count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTSPX4' AND source = 'FVGREV'"
        )
        assert count == 1, f"FVGREV record should be in trade_alerts, found {count}"

        # Cleanup - must delete qualifications first due to FK constraint
        await db_pool.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts WHERE ticker = 'TESTSPX4'
            )
            """
        )
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'TESTSPX4'")

    # NOTE: test_rev_confidence_stored_in_qualifications was removed because
    # backfill no longer creates qualification records. Qualification happens
    # during backtest runs, not during CSV import.

    @pytest.mark.asyncio
    async def test_rev_direction_stays_bullish_bearish(self, client, db_pool):
        """
        CRITICAL TEST: Trade alert direction must be bullish/bearish (NOT long/short).

        Trade alerts represent market sentiment (bullish/bearish).
        Trades/positions represent position direction (long/short).

        The CSV may contain 'bullish'/'bearish' or legacy 'long'/'short'.
        The backfill must ensure trade alerts always use bullish/bearish.
        """
        base_time = datetime.now() - timedelta(days=151)

        csv_rows = [
            # CSV has 'bullish' - should stay as 'bullish'
            self._create_csv_row(
                base_time, "FVGREV,TESTDIR1,bullish,6000.00,75,Demand zone reversal"
            ),
            # CSV has 'bearish' - should stay as 'bearish'
            self._create_csv_row(
                base_time + timedelta(minutes=30),
                "FVGREV,TESTDIR1,bearish,6010.00,80,Demand zone reversal",
            ),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_dir.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200, f"Upload failed: {response.text}"

        # CRITICAL: Verify bias stays as bullish/bearish (column renamed from
        # direction → bias in migration 145; vocabulary unchanged).
        rows = await db_pool.fetch(
            """
            SELECT bias FROM trade_alerts
            WHERE ticker = 'TESTDIR1' AND source = 'FVGREV'
            ORDER BY created_at
            """
        )

        assert len(rows) == 2, f"Expected 2 records, got {len(rows)}"
        assert rows[0]["bias"] == "bullish", (
            f"Bias should stay as 'bullish', got '{rows[0]['bias']}'"
        )
        assert rows[1]["bias"] == "bearish", (
            f"Bias should stay as 'bearish', got '{rows[1]['bias']}'"
        )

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
            self._create_csv_row(base_time, "KDL|TESTSPX5|prior_rth_high:6100.00"),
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


class TestBackfillPreview:
    """Tests for CSV preview endpoint."""

    def _create_csv_content(self, rows: list[str]) -> str:
        """Create CSV content with proper TradingView Pine Logs format."""
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    def _create_csv_row(self, timestamp: datetime, message: str) -> str:
        """Create a single CSV row with timestamp in message (new format)."""
        ts_iso = timestamp.strftime("%Y-%m-%dT%H:%M:%S")
        return f'{ts_iso},"{ts_iso},{message}"'

    @pytest.mark.asyncio
    async def test_preview_shows_detected_types(self, client):
        """Preview should show which data types were detected in auto mode."""
        base_time = datetime.now() - timedelta(days=110)

        csv_rows = [
            self._create_csv_row(base_time, "FVGREV,SPX,bullish,6050.00,75,Demand zone reversal"),
            self._create_csv_row(base_time + timedelta(minutes=1), "MA|SPX|5m8EMA|6048.50"),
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
            self._create_csv_row(base_time, "MA|SPX|5m8EMA|6048.50"),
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

    def _create_csv_row(self, timestamp: datetime, message: str) -> str:
        """Create a single CSV row with timestamp in message (new format)."""
        ts_iso = timestamp.strftime("%Y-%m-%dT%H:%M:%S")
        return f'{ts_iso},"{ts_iso},{message}"'

    @pytest.mark.asyncio
    async def test_unknown_source_prefix_skipped(self, client):
        """Rows with unknown source prefixes should be skipped with error."""
        base_time = datetime.now() - timedelta(days=112)

        csv_rows = [
            self._create_csv_row(base_time, "UNKNOWN,SPX,foo,bar,baz"),
            self._create_csv_row(base_time + timedelta(minutes=1), "MA|SPX|5m8EMA|6048.50"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_unknown.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200
        result = response.json()

        # Unknown row should be skipped as error, valid row should be processed
        assert result["errors"] >= 1 or result["total_rows"] == 1

    @pytest.mark.asyncio
    async def test_zone_scoped_deletion_preserves_other_zone_types(self, client, db_pool):
        """Backfilling SUP zones should only delete 'support' zones, not demand/supply.

        The zone_names parameter in clear_date_range_for_backfill scopes deletion
        so that S/R zone backfills don't wipe FVG zones and vice versa.
        """
        base_time = datetime.now() - timedelta(days=130)

        # Step 1: Backfill a demand zone (FVGNEW)
        fvg_rows = [
            self._create_csv_row(base_time, "FVGNEW|TESTSCOPE1!|demand|6700.00|6680.00"),
        ]
        fvg_csv = self._create_csv_content(fvg_rows)
        files = {"file": ("fvg.csv", io.BytesIO(fvg_csv.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)
        assert response.status_code == 200, f"FVG upload failed: {response.text}"

        # Verify demand zone exists
        demand_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM zones WHERE ticker = 'TESTSCOPE1' AND name = 'demand'"
        )
        assert demand_count == 1, "Demand zone should exist after FVG backfill"

        # Step 2: Backfill a SUP zone at the same timestamp range
        sup_rows = [
            self._create_csv_row(base_time, "SUP|TESTSCOPE1!|6880.00|6920.00"),
        ]
        sup_csv = self._create_csv_content(sup_rows)
        files = {"file": ("sup.csv", io.BytesIO(sup_csv.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)
        assert response.status_code == 200, f"SUP upload failed: {response.text}"

        # Step 3: Verify demand zone is STILL there (not deleted by SUP backfill)
        demand_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM zones WHERE ticker = 'TESTSCOPE1' AND name = 'demand'"
        )
        assert demand_count == 1, "Demand zone should survive SUP backfill (zone-scoped deletion)"

        # Verify support zone was inserted
        support_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM zones WHERE ticker = 'TESTSCOPE1' AND name = 'support'"
        )
        assert support_count == 1, "Support zone should be inserted"

        # Cleanup
        await db_pool.execute("DELETE FROM zones WHERE ticker = 'TESTSCOPE1'")

    @pytest.mark.asyncio
    async def test_fvgrev_skipped_in_explicit_zones_upload(self, client, db_pool):
        """FVGREV rows mixed into a zones CSV should be skipped, not cause errors.

        When uploading with data_type=zones, FVGREV (a trade alert) falls through
        to the zone parser. The non-zone source skip guard returns None, counting
        it as a parse error rather than crashing.
        """
        base_time = datetime.now() - timedelta(days=131)

        csv_rows = [
            # FVGREV is a trade alert source — should be skipped in zones mode
            self._create_csv_row(
                base_time,
                "FVGREV|TESTSKIP1!|bullish|6050|Supply zone reversal|6045|08:24|123456|1H|final|5",
            ),
            # Valid SUP zone — should be inserted
            self._create_csv_row(
                base_time + timedelta(minutes=5),
                "SUP|TESTSKIP1!|6880.00|6920.00",
            ),
        ]
        csv_content = self._create_csv_content(csv_rows)

        # Upload with explicit data_type=zones (query param, not form data)
        files = {"file": ("test_mixed.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post(
            "/alerts/backfill/upload",
            files=files,
            params={"data_type": "zones"},
        )

        assert response.status_code == 200, f"Upload failed: {response.text}"
        result = response.json()

        # FVGREV should be silently skipped (parse_row_by_type returns None)
        # Only the SUP row should be inserted
        assert result["inserted"] == 1, "Only SUP should be inserted, FVGREV silently skipped"

        # SUP should still be inserted successfully
        support_row = await db_pool.fetchrow(
            "SELECT * FROM zones WHERE ticker = 'TESTSKIP1' AND name = 'support'"
        )
        assert support_row is not None, "SUP zone should be inserted despite FVGREV skip"
        assert float(support_row["top_price"]) == 6880.00

        # FVGREV should NOT be in any table
        trade_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTSKIP1'"
        )
        assert trade_count == 0, "FVGREV should NOT be in trade_alerts when uploaded as zones"

        zone_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM zones WHERE ticker = 'TESTSKIP1' AND name NOT IN ('support', 'resistance')"
        )
        assert zone_count == 0, "FVGREV should NOT create a zone record"

        # Cleanup
        await db_pool.execute("DELETE FROM zones WHERE ticker = 'TESTSKIP1'")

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


class TestBackfillAllSourcePrefixes:
    """Verify all documented source prefixes route correctly."""

    def _create_csv_content(self, rows: list[str]) -> str:
        """Create CSV content with proper TradingView Pine Logs format."""
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    def _create_csv_row(self, timestamp: datetime, message: str) -> str:
        """Create a single CSV row with timestamp in message (new format)."""
        ts_iso = timestamp.strftime("%Y-%m-%dT%H:%M:%S")
        return f'{ts_iso},"{ts_iso},{message}"'

    @pytest.mark.asyncio
    async def test_all_trade_alert_sources(self, client, db_pool):
        """Test all sources that should route to trade_alerts."""
        base_time = datetime.now() - timedelta(days=120)

        sources = [
            ("FVGREV", "FVGREV,TESTALL1,bullish,6000.00,75,Demand zone reversal"),
            ("BBREV_CROSS", "BBREV_CROSS,TESTALL1,bearish,5990.00,80,Manual Reversal"),
            ("SPX_0DTE_REV_CROSS", "SPX_0DTE_REV_CROSS|TESTALL1|bullish|BB %B crossover|6500"),
            ("SPX_0DTE_REV_DIV", "SPX_0DTE_REV_DIV|TESTALL1|bearish|Bearish divergence|6480"),
        ]

        for i, (source, message) in enumerate(sources):
            ts = base_time + timedelta(minutes=i)
            csv_rows = [self._create_csv_row(ts, message)]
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
        """Test all sources that should route to levels: MA, KDL, VPL, RVW, 2DVW."""
        base_time = datetime.now() - timedelta(days=121)

        # Test each level source
        sources = [
            ("MA", "MA|TESTALL2|5m8EMA|6048.50"),
            ("KDL", "KDL|TESTALL2|prior_rth_high:6100.00"),
            ("VPL", "VPL|TESTALL2|poc:6080.00"),
            ("RVW", "RVW|TESTALL2|rvw_d:6045.25"),
            ("2DVW", "2DVW|TESTALL2|6042.75"),
        ]

        for i, (source, message) in enumerate(sources):
            ts = base_time + timedelta(minutes=i)
            csv_rows = [self._create_csv_row(ts, message)]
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

    @pytest.mark.asyncio
    async def test_sup_routes_to_zones(self, client, db_pool):
        """SUP (support zone) should route to zones table with name='support'."""
        base_time = datetime.now() - timedelta(days=122)

        csv_rows = [
            self._create_csv_row(base_time, "SUP|TESTSUP1!|6880.00|6920.00"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_sup.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200, f"Upload failed: {response.text}"

        # Verify in zones table with correct name
        row = await db_pool.fetchrow(
            "SELECT * FROM zones WHERE ticker = 'TESTSUP1' AND name = 'support'"
        )
        assert row is not None, "SUP record should be in zones table"
        assert float(row["top_price"]) == 6880.00
        assert float(row["bottom_price"]) == 6920.00
        assert "SUP" in row["tv_alert_message"], "tv_alert_message should contain SUP"

        # Verify NOT in levels or trade_alerts
        levels_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = 'TESTSUP1'"
        )
        assert levels_count == 0, "SUP should NOT be in levels table"

        trade_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE ticker = 'TESTSUP1'"
        )
        assert trade_count == 0, "SUP should NOT be in trade_alerts table"

        # Cleanup
        await db_pool.execute("DELETE FROM zones WHERE ticker = 'TESTSUP1'")

    @pytest.mark.asyncio
    async def test_res_routes_to_zones(self, client, db_pool):
        """RES (resistance zone) should route to zones table with name='resistance'."""
        base_time = datetime.now() - timedelta(days=123)

        csv_rows = [
            self._create_csv_row(base_time, "RES|TESTRES1!|6950.00|6975.00"),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_res.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200, f"Upload failed: {response.text}"

        # Verify in zones table with correct name
        row = await db_pool.fetchrow(
            "SELECT * FROM zones WHERE ticker = 'TESTRES1' AND name = 'resistance'"
        )
        assert row is not None, "RES record should be in zones table"
        assert float(row["top_price"]) == 6950.00
        assert float(row["bottom_price"]) == 6975.00
        assert "RES" in row["tv_alert_message"], "tv_alert_message should contain RES"

        # Cleanup
        await db_pool.execute("DELETE FROM zones WHERE ticker = 'TESTRES1'")

    @pytest.mark.asyncio
    async def test_sup_res_mixed_with_fvg(self, client, db_pool):
        """SUP/RES and FVGNEW should all route to zones without interference."""
        base_time = datetime.now() - timedelta(days=124)

        csv_rows = [
            self._create_csv_row(base_time, "SUP|TESTMIX1!|6800.00|6830.00"),
            self._create_csv_row(base_time + timedelta(minutes=1), "RES|TESTMIX1!|6950.00|6975.00"),
            self._create_csv_row(
                base_time + timedelta(minutes=2), "FVGNEW|TESTMIX1!|demand|6700.00|6680.00"
            ),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_mixed_zones.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200, f"Upload failed: {response.text}"

        # Verify all three zones stored (zones table has no source column, use name)
        sup_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM zones WHERE ticker = 'TESTMIX1' AND name = 'support'"
        )
        assert sup_count == 1, f"Expected 1 support zone, got {sup_count}"

        res_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM zones WHERE ticker = 'TESTMIX1' AND name = 'resistance'"
        )
        assert res_count == 1, f"Expected 1 resistance zone, got {res_count}"

        fvg_count = await db_pool.fetchval(
            "SELECT COUNT(*) FROM zones WHERE ticker = 'TESTMIX1' AND name = 'demand'"
        )
        assert fvg_count == 1, f"Expected 1 demand (FVGNEW) zone, got {fvg_count}"

        # Cleanup
        await db_pool.execute("DELETE FROM zones WHERE ticker = 'TESTMIX1'")


class TestBackfillTimestampPreservation:
    """
    Tests for timestamp preservation during CSV backfill.

    CRITICAL: Backfilled alerts must retain their original timestamps from the CSV,
    NOT be assigned the current time when imported.

    Bug fixed: On 2026-01-26, all backfilled alerts were getting the same timestamp
    (the import time) because the repository was trying to parse a datetime object
    as a string, failing silently, and defaulting to NOW().
    """

    def _create_csv_content(self, rows: list[str]) -> str:
        """Create CSV content with proper TradingView Pine Logs format."""
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    def _create_csv_row(self, timestamp: datetime, message: str) -> str:
        """Create a single CSV row with timestamp in message (new format)."""
        ts_iso = timestamp.strftime("%Y-%m-%dT%H:%M:%S")
        return f'{ts_iso},"{ts_iso},{message}"'

    @pytest.mark.asyncio
    async def test_timestamps_preserved_across_multiple_days(self, client, db_pool):
        """
        CRITICAL TEST: Verify timestamps are preserved correctly across multiple days.

        This test uploads alerts from 5 different days and verifies each alert
        has its correct original timestamp, NOT the import time.
        """
        # Create alerts across 5 different days
        days_ago = [1, 3, 5, 7, 10]
        test_timestamps = []

        csv_rows = []
        for i, _d in enumerate(days_ago):
            ts = datetime(2025, 12, 20 + i, 9, 30 + i * 5, 0)  # Unique time each day
            test_timestamps.append(ts)
            csv_rows.append(
                self._create_csv_row(
                    ts, f"FVGREV,TESTTS,bullish,{6000 + i * 10}.00,{70 + i},Demand zone reversal"
                )
            )

        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_timestamps.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)

        assert response.status_code == 200, f"Upload failed: {response.text}"
        result = response.json()
        assert result.get("total_rows", 0) == 5, f"Expected 5 rows, got {result}"

        # CRITICAL: Verify each alert has its correct timestamp
        records = await db_pool.fetch(
            """
            SELECT created_at, price FROM trade_alerts
            WHERE ticker = 'TESTTS' AND source = 'FVGREV'
            ORDER BY created_at
            """
        )

        assert len(records) == 5, f"Expected 5 records, found {len(records)}"

        from constants.market import PT_TZ

        la_tz = PT_TZ

        for i, record in enumerate(records):
            # Expected timestamp was naive - repository localizes to LA then stores as UTC
            expected_ts = la_tz.localize(test_timestamps[i])
            actual_ts = record["created_at"]

            # Both should now be timezone-aware, compare directly
            time_diff = abs((actual_ts - expected_ts).total_seconds())
            assert time_diff < 1, (
                f"Timestamp mismatch for record {i}: expected {expected_ts}, got {actual_ts} "
                f"(diff: {time_diff}s). This indicates timestamps are being set to NOW() "
                "instead of the original CSV timestamp."
            )

            # Also verify price to ensure we're matching the right records
            expected_price = 6000 + i * 10
            assert float(record["price"]) == expected_price, (
                f"Price mismatch: expected {expected_price}, got {record['price']}"
            )

        # Cleanup
        await db_pool.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts WHERE ticker = 'TESTTS'
            )
            """
        )
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'TESTTS'")


class TestBackfillMetadataPreservation:
    """Backfilled trade alerts must preserve metadata, alert_tvid, and zone_tvid."""

    def _create_csv_content(self, rows: list[str]) -> str:
        header = "Date,Message"
        return "\n".join([header] + rows)

    def _create_csv_row(self, timestamp: datetime, message: str) -> str:
        ts_iso = timestamp.strftime("%Y-%m-%dT%H:%M:%S")
        return f'{ts_iso},"{ts_iso},{message}"'

    @pytest.mark.asyncio
    async def test_fvgrev_backfill_preserves_metadata(self, client, db_pool):
        """FVGREV backfill must store metadata (confirm_time, tvid) and dedicated TVID columns."""
        ts = datetime(2026, 1, 15, 10, 0, 0)
        msg = "FVGREV|192837|BFTST|bearish|25748.5|Supply zone reversal|25801.75|10:00|969600|1H|final|5"
        csv = self._create_csv_content([self._create_csv_row(ts, msg)])

        response = await client.post(
            "/alerts/backfill/upload",
            files={"file": ("test_fvgrev.csv", io.BytesIO(csv.encode()), "text/csv")},
            data={"data_type": "trade_alerts"},
        )
        assert response.status_code == 200

        row = await db_pool.fetchrow(
            "SELECT metadata, alert_tvid, zone_tvid FROM trade_alerts WHERE ticker = 'BFTST'"
        )
        assert row is not None, "FVGREV alert should be stored"

        # Metadata must be populated (not NULL)
        import json

        metadata = (
            json.loads(row["metadata"]) if isinstance(row["metadata"], str) else row["metadata"]
        )
        assert metadata is not None, (
            "metadata must not be NULL — confirm_time and tvid carry forward through backfill"
        )
        assert metadata["confirm_time"] == "10:00"
        assert metadata["tvid"] == "192837"

        # Dedicated columns must be populated
        assert row["alert_tvid"] == "192837"
        assert row["zone_tvid"] == "969600"

        # Cleanup
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = 'BFTST'")


class TestGlobalMaxTsReplacement:
    """The CSV replacement window should use the global max timestamp across all
    source types, not per-source max. When a source stops generating alerts
    (e.g., due to a filter), existing alerts beyond that source's last entry
    but within the CSV's overall coverage should still be replaced."""

    def _create_csv_content(self, rows: list[str]) -> str:
        header = "Date,Message"
        lines = [header] + rows
        return "\n".join(lines)

    def _create_csv_row(self, timestamp: datetime, message: str) -> str:
        ts_iso = timestamp.strftime("%Y-%m-%dT%H:%M:%S")
        return f'{ts_iso},"{ts_iso},{message}"'

    @pytest.mark.asyncio
    async def test_global_max_ts_replaces_beyond_source_range(self, client, db_pool):
        """Under force_replace, an FVGREV alert at T+3h is replaced when FVGNEW rows
        extend to T+4h, even though no FVGREV rows exist past T+1h.

        Replacement only happens under force_replace — the default upload is additive.
        """
        base = datetime(2024, 6, 1, 10, 0, 0)
        ticker = "GMTST"

        # Pre-existing FVGREV alert at T+3h (will be orphaned by new CSV)
        await db_pool.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price,
                                      tv_alert_message, created_at)
            VALUES (gen_random_uuid(), $1, 'FVGREV', 'bullish', 25000,
                    'FVGREV|test|bullish|25000', $2)
            """,
            ticker,
            base + timedelta(hours=3),
        )

        # CSV: FVGREV only at T+1h, but FVGNEW extends to T+4h
        csv_rows = [
            self._create_csv_row(
                base + timedelta(hours=1),
                f"FVGREV|776400|{ticker}|bullish|25100|Demand zone reversal|25050|11:00|122400|1H|final|5",
            ),
            self._create_csv_row(
                base + timedelta(hours=2),
                f"FVGNEW|z1|{ticker}|demand|25200|25100",
            ),
            self._create_csv_row(
                base + timedelta(hours=4),
                f"FVGNEW|z2|{ticker}|demand|25300|25200",
            ),
        ]
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_global_max.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload?force_replace=true", files=files)
        assert response.status_code == 200, f"Upload failed: {response.text}"

        # The pre-existing FVGREV at T+3h should be replaced
        active = await db_pool.fetchval(
            """
            SELECT COUNT(*) FROM trade_alerts
            WHERE ticker = $1 AND source = 'FVGREV'
            AND replaced_by_backfill_id IS NULL
            """,
            ticker,
        )
        assert active == 1, f"Expected 1 active FVGREV (the new one at T+1h), got {active}"

        replaced = await db_pool.fetchval(
            """
            SELECT COUNT(*) FROM trade_alerts
            WHERE ticker = $1 AND source = 'FVGREV'
            AND replaced_by_backfill_id IS NOT NULL
            """,
            ticker,
        )
        assert replaced == 1, f"Expected 1 replaced FVGREV (the old one at T+3h), got {replaced}"

        # Cleanup
        await db_pool.execute("DELETE FROM trade_alerts WHERE ticker = $1", ticker)
        await db_pool.execute("DELETE FROM zones WHERE ticker = $1", ticker)

    @pytest.mark.asyncio
    async def test_default_upload_is_additive(self, client, db_pool):
        """A default upload replaces nothing and skips rows the live feed already covers.

        This is the 2026-07-09 regression: a thinned 10-minute CSV took ownership of the
        full day and buried the dense 5-minute live rows it overlapped. Here the CSV is
        10-minute and the live rows 5-minute over the same hour; every CSV row must find
        a live row within half its own spacing and yield, leaving the live data intact.
        """
        base = datetime(2024, 7, 1, 10, 0, 0)
        ticker = "ADDTST"

        for i in range(12):  # 5-minute live rows across the hour
            await db_pool.execute(
                """
                INSERT INTO levels (created_at, ticker, name, price, source, display_name,
                                    tv_alert_message)
                VALUES ($1, $2, 'rvw_d', 6000, 'RVW', 'Daily VWAP', 'live')
                """,
                base + timedelta(minutes=5 * i),
                ticker,
            )

        # 10-minute CSV covering the same hour, plus one row in a genuine hole at T+2h
        csv_rows = [
            self._create_csv_row(base + timedelta(minutes=10 * i), f"RVW|{ticker}|rvw_d:6001")
            for i in range(6)
        ]
        csv_rows.append(self._create_csv_row(base + timedelta(hours=2), f"RVW|{ticker}|rvw_d:6002"))
        csv_content = self._create_csv_content(csv_rows)

        files = {"file": ("test_additive.csv", io.BytesIO(csv_content.encode()), "text/csv")}
        response = await client.post("/alerts/backfill/upload", files=files)
        assert response.status_code == 200, f"Upload failed: {response.text}"
        result = response.json()

        assert result["replaced"] == 0, "Additive upload must replace nothing"
        assert result["skipped_already_covered"] == 6, (
            f"All 6 overlapping rows should yield, got {result['skipped_already_covered']}"
        )
        assert result["inserted"] == 1, "Only the row in the hole should insert"

        live_intact = await db_pool.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = $1 AND price = 6000"
            " AND replaced_by_backfill_id IS NULL",
            ticker,
        )
        assert live_intact == 12, f"All 12 live rows must survive, got {live_intact}"

        await db_pool.execute("DELETE FROM levels WHERE ticker = $1", ticker)
