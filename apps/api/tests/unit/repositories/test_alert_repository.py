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
    # Insert sample trade alerts
    await db.execute("""
        INSERT INTO trade_alerts (ticker, source, direction, price, tv_alert_message, traded, created_at)
        VALUES
            ('SPX', 'REV', 'bullish', 6000.00, 'Bullish pin bar', FALSE, NOW()),
            ('SPX', 'REV', 'bearish', 6010.00, 'Bearish engulfing', TRUE, NOW() - INTERVAL '1 hour'),
            ('SPY', 'REV', 'bullish', 600.00, 'Bullish hammer', FALSE, NOW())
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
        # raw_score comes from LEFT JOIN with trade_alert_confidences (may be None)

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


class TestGetIndicatorVersions:
    """Tests for get_indicator_versions method."""

    @pytest.mark.asyncio
    async def test_returns_counts_for_source(self, db_with_alerts):
        """Should return counts for the specified source."""
        repo = AlertRepository(db_with_alerts)

        versions = await repo.get_indicator_versions("REV")

        assert len(versions) == 1
        assert versions[0]["source"] == "REV"
        assert versions[0]["count"] == 3

    @pytest.mark.asyncio
    async def test_returns_empty_for_unknown_source(self, db):
        """Should return empty list for unknown source."""
        repo = AlertRepository(db)

        versions = await repo.get_indicator_versions("UNKNOWN")

        assert versions == []


class TestGetSkippedAlerts:
    """Tests for get_skipped_alerts method."""

    @pytest.mark.asyncio
    async def test_returns_skipped_alerts(self, db):
        """Should return alerts with action='skip' in qualification."""
        repo = AlertRepository(db)

        # Insert alert with skip qualification
        alert_id = uuid4()
        conf_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, created_at)
            VALUES ($1, 'SPX', 'REV', 'bullish', 6000.00, 'Low confidence alert', NOW())
        """,
            alert_id,
        )

        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details, created_at)
            VALUES ($1, $2, 50, 40, '{"action": "skip", "reason": "Low confidence"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        skipped = await repo.get_skipped_alerts()

        assert len(skipped) == 1
        assert skipped[0]["id"] == alert_id

    @pytest.mark.asyncio
    async def test_excludes_non_skipped(self, db):
        """Should not return alerts that weren't skipped."""
        repo = AlertRepository(db)

        # Insert alert with trade qualification (not skip)
        alert_id = uuid4()
        conf_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, created_at)
            VALUES ($1, 'SPX', 'REV', 'bullish', 6000.00, 'High confidence', NOW())
        """,
            alert_id,
        )

        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details, created_at)
            VALUES ($1, $2, 80, 85, '{"action": "trade"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        skipped = await repo.get_skipped_alerts()

        assert len(skipped) == 0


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


class TestMarkAlertTraded:
    """Tests for mark_alert_traded method."""

    @pytest.mark.asyncio
    async def test_marks_alert_as_traded(self, db_with_alerts):
        """Should mark an untraded alert as traded."""
        repo = AlertRepository(db_with_alerts)

        # Get an untraded alert
        row = await db_with_alerts.fetchrow(
            "SELECT id FROM trade_alerts WHERE traded = FALSE LIMIT 1"
        )

        result = await repo.mark_alert_traded(row["id"])

        assert result is True

        # Verify it's traded
        updated = await db_with_alerts.fetchrow(
            "SELECT traded FROM trade_alerts WHERE id = $1", row["id"]
        )
        assert updated["traded"] is True

    @pytest.mark.asyncio
    async def test_returns_false_for_nonexistent(self, db):
        """Should return False for nonexistent alert."""
        repo = AlertRepository(db)

        result = await repo.mark_alert_traded(uuid4())

        assert result is False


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

        alert_id = await repo.store_trade_alert(alert)

        assert alert_id is not None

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

        first_id = await repo.store_trade_alert(alert)
        second_id = await repo.store_trade_alert(alert)

        assert first_id == second_id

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

        alert_id = await repo.store_trade_alert(alert)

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
    """Tests for store_confidence method."""

    @pytest.mark.asyncio
    async def test_stores_confidence_record(self, db):
        """Should store a confidence record with qualification details."""
        repo = AlertRepository(db)

        # First create an alert
        alert_id = await repo.store_trade_alert(
            {
                "ticker": "SPX",
                "source": "REV",
                "direction": "bullish",
                "price": 6000.00,
            }
        )

        # Create a mock qualification result
        class MockQualificationResult:
            confidence = 80
            action = "trade"
            skip_reason = None
            tags = ["level_support"]
            stop_loss_pct = 30.0
            profit_target_pct = 50.0
            nearest_support = 5990.0
            nearest_resistance = 6010.0
            confluence_count = 2
            directional_bias = "bullish"
            qualification_trace = [{"step": "start", "result": "proceed"}]

        result = MockQualificationResult()

        conf_id = await repo.store_confidence(alert_id, 75, result)

        assert conf_id is not None

        row = await db.fetchrow("SELECT * FROM trade_alert_confidences WHERE id = $1", conf_id)
        assert row["raw_score"] == 75
        assert row["qualified_score"] == 80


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
    async def test_skips_duplicate_price(self, db):
        """Should not store duplicate level with same price."""
        repo = AlertRepository(db)

        await repo.store_level(ticker="SPX", name="vwap", price=6000.00)
        await repo.store_level(ticker="SPX", name="vwap", price=6000.00)

        rows = await db.fetch("SELECT * FROM levels WHERE ticker = 'SPX' AND name = 'vwap'")
        assert len(rows) == 1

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


class TestCheckZoneFills:
    """Tests for check_zone_fills method."""

    @pytest.mark.asyncio
    async def test_fills_zone_when_price_in_range(self, db):
        """Should mark zone as filled when price enters zone."""
        repo = AlertRepository(db)

        await repo.store_zone(ticker="SPX", zone_type="demand", top=6010.00, bottom=6000.00)

        filled = await repo.check_zone_fills("SPX", 6005.00)

        assert len(filled) == 1
        assert filled[0]["name"] == "demand"

    @pytest.mark.asyncio
    async def test_no_fill_when_price_outside(self, db):
        """Should not fill zone when price is outside."""
        repo = AlertRepository(db)

        await repo.store_zone(ticker="SPX", zone_type="demand", top=6010.00, bottom=6000.00)

        filled = await repo.check_zone_fills("SPX", 6020.00)

        assert len(filled) == 0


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

        await repo.store_gap(ticker="SPX", distance=10.0, direction="up", fill_price=5990.00)
        await repo.store_gap(ticker="SPX", distance=15.0, direction="down", fill_price=6010.00)

        # First gap should be filled
        rows = await db.fetch("SELECT * FROM gaps WHERE ticker = 'SPX' ORDER BY created_at")
        assert rows[0]["filled_at"] is not None
        assert rows[1]["filled_at"] is None


class TestCheckGapFill:
    """Tests for check_gap_fill method."""

    @pytest.mark.asyncio
    async def test_fills_up_gap(self, db):
        """Should fill up gap when price drops to fill level."""
        repo = AlertRepository(db)

        await repo.store_gap(ticker="SPX", distance=10.0, direction="up", fill_price=5990.00)

        filled = await repo.check_gap_fill("SPX", 5985.00)

        assert len(filled) == 1
        assert filled[0]["direction"] == "up"

    @pytest.mark.asyncio
    async def test_fills_down_gap(self, db):
        """Should fill down gap when price rises to fill level."""
        repo = AlertRepository(db)

        await repo.store_gap(ticker="SPX", distance=10.0, direction="down", fill_price=6010.00)

        filled = await repo.check_gap_fill("SPX", 6015.00)

        assert len(filled) == 1
        assert filled[0]["direction"] == "down"

    @pytest.mark.asyncio
    async def test_no_fill_when_price_not_reached(self, db):
        """Should not fill gap when price doesn't reach fill level."""
        repo = AlertRepository(db)

        await repo.store_gap(ticker="SPX", distance=10.0, direction="up", fill_price=5990.00)

        filled = await repo.check_gap_fill("SPX", 6000.00)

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
        alert_id = await repo.store_trade_alert(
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
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details, created_at)
            VALUES ($1, $2, 75, 80, '{"action": "trade"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        # Create pending trade with approval_required=True
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (id, ticker, direction, status, entry_price, stop_loss_pct,
                              profit_target_pct, trade_alert_confidence_id,
                              approval_required, trading_account)
            VALUES ($1, 'SPX', 'bullish', 'pending', 6000.00, 30, 50, $2, TRUE, 'test')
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
        alert_id = await repo.store_trade_alert(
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
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details, created_at)
            VALUES ($1, $2, 75, 80, '{"action": "trade"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        # Create pending trade with approval_required=False (default)
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (id, ticker, direction, status, entry_price, stop_loss_pct,
                              profit_target_pct, trade_alert_confidence_id,
                              approval_required, trading_account)
            VALUES ($1, 'SPX', 'bullish', 'pending', 6000.00, 30, 50, $2, FALSE, 'test')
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
        alert_id = await repo.store_trade_alert(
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
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details, created_at)
            VALUES ($1, $2, 50, 40, '{"action": "skip", "reason": "Low confidence"}'::jsonb, NOW())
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
        alert_id = await repo.store_trade_alert(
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
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details, created_at)
            VALUES ($1, $2, 75, 80, '{"action": "trade"}'::jsonb, NOW())
        """,
            conf_id,
            alert_id,
        )

        # Create OPEN trade (not pending) with approval_required=True
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (id, ticker, direction, status, entry_price, stop_loss_pct,
                              profit_target_pct, trade_alert_confidence_id,
                              approval_required, trading_account)
            VALUES ($1, 'SPX', 'bullish', 'open', 6000.00, 30, 50, $2, TRUE, 'test')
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
