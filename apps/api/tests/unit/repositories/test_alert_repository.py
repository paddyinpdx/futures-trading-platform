"""
Unit tests for AlertRepository.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

import pytest
from uuid import uuid4

from repositories.alerts import AlertRepository


@pytest.fixture
async def db_with_alerts(db):
    """Database connection with sample alert data."""
    # Insert sample trade alerts
    await db.execute("""
        INSERT INTO trade_alerts (ticker, source, direction, confidence, price, message, traded, created_at)
        VALUES
            ('SPX', 'REV', 'bullish', 75, 6000.00, 'Bullish pin bar', FALSE, NOW()),
            ('SPX', 'REV', 'bearish', 65, 6010.00, 'Bearish engulfing', TRUE, NOW() - INTERVAL '1 hour'),
            ('SPY', 'REV', 'bullish', 80, 600.00, 'Bullish hammer', FALSE, NOW())
    """)

    # Insert sample level alerts
    await db.execute("""
        INSERT INTO level_alerts (ticker, source, level_name, level_price, current_price, distance, proximity_type, message, created_at)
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
        assert "raw_confidence" in alert
        assert "timestamp" in alert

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


class TestGetSkippedSignals:
    """Tests for get_skipped_signals method."""

    @pytest.mark.asyncio
    async def test_returns_skipped_signals(self, db):
        """Should return signals with action='skip' in qualification."""
        repo = AlertRepository(db)

        # Insert alert with skip qualification
        alert_id = uuid4()
        conf_id = uuid4()
        await db.execute("""
            INSERT INTO trade_alerts (id, ticker, source, direction, confidence, price, message, confidence_id, created_at)
            VALUES ($1, 'SPX', 'REV', 'bullish', 50, 6000.00, 'Low confidence signal', $2, NOW())
        """, alert_id, conf_id)

        await db.execute("""
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details, created_at)
            VALUES ($1, $2, 50, 40, '{"action": "skip", "reason": "Low confidence"}'::jsonb, NOW())
        """, conf_id, alert_id)

        skipped = await repo.get_skipped_signals()

        assert len(skipped) == 1
        assert skipped[0]["id"] == alert_id

    @pytest.mark.asyncio
    async def test_excludes_non_skipped(self, db):
        """Should not return signals that weren't skipped."""
        repo = AlertRepository(db)

        # Insert alert with trade qualification (not skip)
        alert_id = uuid4()
        conf_id = uuid4()
        await db.execute("""
            INSERT INTO trade_alerts (id, ticker, source, direction, confidence, price, message, confidence_id, created_at)
            VALUES ($1, 'SPX', 'REV', 'bullish', 80, 6000.00, 'High confidence', $2, NOW())
        """, alert_id, conf_id)

        await db.execute("""
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details, created_at)
            VALUES ($1, $2, 80, 85, '{"action": "trade"}'::jsonb, NOW())
        """, conf_id, alert_id)

        skipped = await repo.get_skipped_signals()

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
