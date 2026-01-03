"""
Integration tests for TradeManager.

Tests the full flow of trade management with real PostgreSQL database.
"""

import pytest
from datetime import datetime, time
from decimal import Decimal
from uuid import UUID

import pytz

from core.trade_manager import TradeManager


@pytest.fixture
def trading_config():
    """Minimal trading configuration for tests."""
    return {
        "timezone": "America/Los_Angeles",
        "market_open": "06:30",
        "market_close": "13:00",
        "last_entry_time": "12:30",
        "default_mode": "runner",
        "min_confidence": 70,
        "accounts": [
            {
                "name": "Demo",
                "type": "demo",
                "account_hash": None,
                "default_ticker": "SPX",
                "enabled": True,
            }
        ],
        "active_account": "Demo",
        "signal_qualification": {
            "enabled": True,
            "rules": [],
        },
        "modes": {
            "runner": {
                "profit_target": 100,
                "stop_loss": 50,
            },
            "scalper": {
                "profit_target": 30,
                "stop_loss": 25,
            },
        },
    }


@pytest.fixture
async def trade_manager(db, trading_config):
    """Create TradeManager with test database."""
    return TradeManager(db, trading_config, schwab_clients={})


class TestStoreTradeAlert:
    """Tests for store_trade_alert flow."""

    @pytest.mark.asyncio
    async def test_stores_alert_and_returns_id(self, trade_manager, db):
        """Should store trade alert and return UUID."""
        alert = {
            "ticker": "SPX",
            "source": "REV",
            "direction": "bullish",
            "confidence": 75,
            "price": 6000.50,
            "message": "Bullish reversal signal",
        }

        alert_id = await trade_manager.store_trade_alert(alert)

        assert isinstance(alert_id, UUID)

        # Verify in database
        row = await db.fetchrow(
            "SELECT * FROM trade_alerts WHERE id = $1",
            alert_id
        )
        assert row is not None
        assert row["ticker"] == "SPX"
        assert row["direction"] == "bullish"

    @pytest.mark.asyncio
    async def test_deduplicates_identical_alerts(self, trade_manager, db):
        """Should deduplicate identical alerts within 60 seconds."""
        alert = {
            "ticker": "SPX",
            "source": "REV",
            "direction": "bullish",
            "confidence": 75,
            "price": 6000.50,
            "message": "Bullish reversal signal",
        }

        # Store twice
        id1 = await trade_manager.store_trade_alert(alert)
        id2 = await trade_manager.store_trade_alert(alert)

        # Should return same ID (deduplicated)
        assert id1 == id2


class TestStoreLevelAlert:
    """Tests for store_level_alert flow."""

    @pytest.mark.asyncio
    async def test_stores_level_alert(self, trade_manager, db):
        """Should store level alert and return UUID."""
        alert_id = await trade_manager.store_level_alert(
            ticker="SPX",
            level_name="PrevHigh",
            level_price=6050.0,
            current_price=6045.0,
            distance=5.0,
            proximity_type="near",
            message="Approaching PrevHigh",
            source="KDL"
        )

        assert isinstance(alert_id, UUID)

        # Verify in database
        row = await db.fetchrow(
            "SELECT * FROM level_alerts WHERE id = $1",
            alert_id
        )
        assert row is not None
        assert row["level_name"] == "PrevHigh"


class TestStoreLevel:
    """Tests for store_level flow."""

    @pytest.mark.asyncio
    async def test_stores_new_level(self, trade_manager, db):
        """Should store new level in database."""
        await trade_manager.store_level(
            ticker="SPX",
            name="PrevHigh",
            price=6050.25,
            source="KDL",
            display_name="Previous Day High"
        )

        row = await db.fetchrow(
            "SELECT * FROM levels WHERE name = $1 AND ticker = $2 ORDER BY created_at DESC LIMIT 1",
            "PrevHigh", "SPX"
        )
        assert row is not None
        assert float(row["price"]) == 6050.25


class TestStoreZone:
    """Tests for store_zone flow."""

    @pytest.mark.asyncio
    async def test_stores_fvg_zone(self, trade_manager, db):
        """Should store FVG zone in database."""
        await trade_manager.store_zone(
            ticker="SPX",
            zone_type="bull_fvg",  # lowercase to trigger "bull" detection
            top=6020.0,
            bottom=6015.0,
            source="FVG"
        )

        row = await db.fetchrow(
            "SELECT * FROM zones WHERE ticker = $1 ORDER BY created_at DESC LIMIT 1",
            "SPX"
        )
        assert row is not None
        assert row["name"] == "demand"  # "bull" in zone_type -> "demand"
        assert float(row["top_price"]) == 6020.0
        assert float(row["bottom_price"]) == 6015.0


class TestStoreGap:
    """Tests for store_gap flow."""

    @pytest.mark.asyncio
    async def test_stores_gap(self, trade_manager, db):
        """Should store gap in database."""
        await trade_manager.store_gap(
            ticker="SPX",
            distance=10.5,
            direction="up",
            fill_price=6040.0
        )

        row = await db.fetchrow(
            "SELECT * FROM gaps WHERE ticker = $1 ORDER BY created_at DESC LIMIT 1",
            "SPX"
        )
        assert row is not None
        assert row["direction"] == "up"
        assert float(row["distance"]) == 10.5


class TestGetOpenTrades:
    """Tests for get_open_trades flow."""

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_trades(self, trade_manager):
        """Should return empty list when no open trades."""
        trades = await trade_manager.get_open_trades()

        assert trades == []

    @pytest.mark.asyncio
    async def test_returns_open_trades(self, trade_manager, db):
        """Should return open trades from database."""
        # Insert a test trade
        await db.execute("""
            INSERT INTO trades (
                ticker, schwab_account, direction, option_type, strike,
                entry_price, entry_option_price, status
            ) VALUES (
                'SPX', 'Demo', 'bullish', 'call', 6000,
                5995, 2.50, 'open'
            )
        """)

        trades = await trade_manager.get_open_trades()

        assert len(trades) == 1
        assert trades[0]["ticker"] == "SPX"
        assert trades[0]["status"] == "open"


class TestRepositoryDelegation:
    """Tests for repository delegation patterns."""

    @pytest.mark.asyncio
    async def test_alert_repo_used_for_storage(self, trade_manager, db):
        """Should use AlertRepository for alert storage."""
        alert = {
            "ticker": "SPX",
            "source": "REV",
            "direction": "bullish",
            "confidence": 75,
            "price": 6000.50,
            "message": "Test alert",
        }

        alert_id = await trade_manager.store_trade_alert(alert)

        # Verify the alert was stored via repository
        from repositories.alerts import AlertRepository
        repo = AlertRepository(db)
        stored_alert = await repo.get_alert_by_id(alert_id)
        assert stored_alert is not None

    @pytest.mark.asyncio
    async def test_trade_repo_used_for_queries(self, trade_manager, db):
        """Should use TradeRepository for trade queries."""
        # Insert test trade
        await db.execute("""
            INSERT INTO trades (
                ticker, schwab_account, direction, option_type, strike,
                entry_price, entry_option_price, status, management_mode
            ) VALUES (
                'SPX', 'Demo', 'bullish', 'call', 6000,
                5995, 2.50, 'open', 'runner'
            )
        """)

        # Get open trades via manager (which delegates to repository)
        trades = await trade_manager.get_open_trades()

        # Should find the trade
        assert len(trades) == 1

        # Also verify TradeRepository returns same result
        from repositories.trades import TradeRepository
        repo = TradeRepository(db)
        repo_trades = await repo.get_open_trades()
        assert len(repo_trades) == len(trades)


class TestConfidenceStorage:
    """Tests for confidence storage flow."""

    @pytest.mark.asyncio
    async def test_stores_confidence_record(self, trade_manager, db):
        """Should store confidence record with qualification details."""
        from core.signal_qualifier import SignalQualificationResult

        # First store an alert
        alert = {
            "ticker": "SPX",
            "source": "REV",
            "direction": "bullish",
            "confidence": 75,
            "price": 6000.50,
            "message": "Test alert",
        }
        alert_id = await trade_manager.store_trade_alert(alert)

        # Create a qualification result (dataclass with required fields)
        qual_result = SignalQualificationResult(
            action="trade",
            confidence=80,
            original_confidence=75,
            stop_loss_pct=50.0,
            profit_target_pct=100.0,
            tags=[],
            skip_reason=None,
            nearest_support={"name": "PrevLow", "price": 5990.0},
            nearest_resistance={"name": "PrevHigh", "price": 6010.0},
            confluence_count=2,
        )

        # Store confidence
        confidence_id = await trade_manager.store_confidence(
            alert_id=alert_id,
            raw_score=75,
            qualification_result=qual_result
        )

        assert isinstance(confidence_id, UUID)

        # Verify in database
        row = await db.fetchrow(
            "SELECT * FROM trade_alert_confidences WHERE id = $1",
            confidence_id
        )
        assert row is not None
        assert row["raw_score"] == 75
        assert row["qualified_score"] == 80


class TestMarketHours:
    """Tests for market hours checking."""

    @pytest.mark.asyncio
    async def test_is_market_hours_during_session(self, trade_manager):
        """Should return True during market hours."""
        # Create a time during market hours
        tz = pytz.timezone("America/Los_Angeles")
        market_time = datetime(2024, 1, 3, 10, 0, tzinfo=tz)

        result = trade_manager.is_market_hours(market_time.time())

        assert result is True

    @pytest.mark.asyncio
    async def test_is_market_hours_before_open(self, trade_manager):
        """Should return False before market open."""
        result = trade_manager.is_market_hours(time(5, 0))

        assert result is False

    @pytest.mark.asyncio
    async def test_is_market_hours_after_close(self, trade_manager):
        """Should return False after market close."""
        result = trade_manager.is_market_hours(time(14, 0))

        assert result is False
