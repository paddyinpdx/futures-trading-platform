"""
Unit tests for TradeOpeningSubscriber pipeline invariant:
Every qualified alert must end with either has_trade=true OR trade_skip_reason set.

Uses real database via testcontainers to verify actual DB state after each scenario.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from events.types import TradeAlertQualifiedEvent
from subscribers.alert_subscriber import TradeOpeningSubscriber


def _make_event(alert_id: str, qual_id: str, **overrides) -> TradeAlertQualifiedEvent:
    """Create a minimal TradeAlertQualifiedEvent for testing."""
    defaults = {
        "alert_id": alert_id,
        "ticker": "MES",
        "source": "REV",
        "message": "REV|MES|long|6000",
        "direction": "long",
        "price": 6000.0,
        "icons": "",
        "timestamp": datetime.now(timezone.utc),
        "trade_alert_qualification_id": qual_id,
        "qualification_details": {"action": "trade", "tags": []},
        "qualification_tags": [],
        "trade_opened": False,
        "trade_id": None,
        "time_context": None,
        "backtest_run_id": None,
    }
    defaults.update(overrides)
    return TradeAlertQualifiedEvent(**defaults)  # type: ignore[arg-type]  # test dict unpacking


async def _insert_alert_and_qualification(db) -> tuple[str, str]:
    """Insert a trade_alert and a qualification with action='trade', return (alert_id, qual_id)."""
    alert_id = uuid4()
    qual_id = uuid4()

    await db.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
        VALUES ($1, 'MES', 'REV', 'long', 6000.00, 'REV|MES|long|6000')
        """,
        alert_id,
    )
    await db.execute(
        """
        INSERT INTO trade_alert_qualifications
            (id, trade_alert_id, qualification_details, backtest_run_id)
        VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb, NULL)
        """,
        qual_id,
        alert_id,
    )

    return str(alert_id), str(qual_id)


async def _get_skip_reason(db, alert_id: str) -> str | None:
    """Query the trade_skip_reason for a given alert's qualification."""
    row = await db.fetchrow(
        """
        SELECT trade_skip_reason
        FROM trade_alert_qualifications
        WHERE trade_alert_id = $1 AND backtest_run_id IS NULL
        """,
        __import__("uuid").UUID(alert_id),
    )
    return row["trade_skip_reason"] if row else None


class TestTradeOpeningInvariant:
    """Verify that every non-trade outcome writes trade_skip_reason to the DB."""

    def _make_subscriber(self, db, trading_engine=None) -> TradeOpeningSubscriber:
        # REV-family alerts always call close_opposing_for_rev_exit, so mock it
        if trading_engine is not None:
            trading_engine.close_opposing_for_rev_exit = AsyncMock(return_value=0)
        return TradeOpeningSubscriber(
            get_trading_engine=lambda: trading_engine,
            get_profile_config_service=lambda: None,
            get_db_pool=lambda: db,
        )

    @pytest.mark.asyncio
    async def test_no_trading_engine_sets_skip_reason(self, db):
        """When no trading engine is available, trade_skip_reason is written to DB."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        subscriber = self._make_subscriber(db, trading_engine=None)

        result = await subscriber.handle(_make_event(alert_id, qual_id))

        assert result["action"] == "skip"
        skip_reason = await _get_skip_reason(db, alert_id)
        assert skip_reason == "no_trading_engine"

    @pytest.mark.asyncio
    async def test_trade_opened_no_skip_reason(self, db):
        """When trade opens successfully, trade_skip_reason remains NULL."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        engine = AsyncMock()
        engine.open_trade_from_qualified_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )
        subscriber = self._make_subscriber(db, trading_engine=engine)

        result = await subscriber.handle(_make_event(alert_id, qual_id))

        assert result["action"] == "opened"
        skip_reason = await _get_skip_reason(db, alert_id)
        assert skip_reason is None

    @pytest.mark.asyncio
    async def test_approval_required_no_skip_reason(self, db):
        """When trade needs approval (pending), trade_skip_reason remains NULL."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        engine = AsyncMock()
        engine.open_trade_from_qualified_alert = AsyncMock(
            return_value={"action": "approval_required", "trade_id": str(uuid4()), "trade": {}}
        )
        subscriber = self._make_subscriber(db, trading_engine=engine)

        result = await subscriber.handle(_make_event(alert_id, qual_id))

        assert result["action"] == "approval_required"
        skip_reason = await _get_skip_reason(db, alert_id)
        assert skip_reason is None

    @pytest.mark.asyncio
    async def test_pending_no_skip_reason(self, db):
        """When engine returns pending, trade_skip_reason remains NULL."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        engine = AsyncMock()
        engine.open_trade_from_qualified_alert = AsyncMock(
            return_value={"action": "pending", "trade_id": str(uuid4()), "trade": {}}
        )
        subscriber = self._make_subscriber(db, trading_engine=engine)

        result = await subscriber.handle(_make_event(alert_id, qual_id))

        assert result["action"] == "pending"
        skip_reason = await _get_skip_reason(db, alert_id)
        assert skip_reason is None

    @pytest.mark.asyncio
    async def test_engine_error_sets_skip_reason(self, db):
        """When engine returns error, trade_skip_reason is written to DB."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        engine = AsyncMock()
        engine.open_trade_from_qualified_alert = AsyncMock(
            return_value={"action": "error", "reason": "unexpected action: foo"}
        )
        subscriber = self._make_subscriber(db, trading_engine=engine)

        result = await subscriber.handle(_make_event(alert_id, qual_id))

        assert result["action"] == "error"
        skip_reason = await _get_skip_reason(db, alert_id)
        assert skip_reason is not None
        assert "trade_skipped" in skip_reason
        assert "unexpected action: foo" in skip_reason

    @pytest.mark.asyncio
    async def test_engine_skip_sets_skip_reason(self, db):
        """When engine returns skip action, trade_skip_reason is written to DB."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        engine = AsyncMock()
        engine.open_trade_from_qualified_alert = AsyncMock(
            return_value={"action": "skip", "reason": "trading_disabled"}
        )
        subscriber = self._make_subscriber(db, trading_engine=engine)

        result = await subscriber.handle(_make_event(alert_id, qual_id))

        assert result["action"] == "skip"
        skip_reason = await _get_skip_reason(db, alert_id)
        assert skip_reason is not None
        assert "trade_skipped" in skip_reason
        assert "trading_disabled" in skip_reason

    @pytest.mark.asyncio
    async def test_rev_exit_only_closes_opposing_but_no_trade(self, db):
        """REV with action=exit_only calls close_opposing but does NOT open a trade."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        engine = AsyncMock()
        engine.close_opposing_for_rev_exit = AsyncMock(return_value=2)
        engine.open_trade_from_qualified_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )
        subscriber = TradeOpeningSubscriber(
            get_trading_engine=lambda: engine,
            get_profile_config_service=lambda: None,
            get_db_pool=lambda: db,
        )
        event = _make_event(
            alert_id,
            qual_id,
            qualification_details={
                "action": "exit_only",
                "tags": ["rev_exit_only"],
                "skip_reason": "outside_allowed_window:07:00",
            },
        )

        result = await subscriber.handle(event)

        assert result["action"] == "close_only"
        engine.close_opposing_for_rev_exit.assert_called_once()
        engine.open_trade_from_qualified_alert.assert_not_called()

        skip_reason = await _get_skip_reason(db, alert_id)
        assert skip_reason == "outside_allowed_window:07:00"

    @pytest.mark.asyncio
    async def test_rev_trade_action_opens_trade_after_closing(self, db):
        """REV with action=trade calls close_opposing AND opens a trade."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        engine = AsyncMock()
        engine.close_opposing_for_rev_exit = AsyncMock(return_value=1)
        engine.open_trade_from_qualified_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )
        subscriber = TradeOpeningSubscriber(
            get_trading_engine=lambda: engine,
            get_profile_config_service=lambda: None,
            get_db_pool=lambda: db,
        )
        event = _make_event(alert_id, qual_id)  # default action="trade"

        result = await subscriber.handle(event)

        assert result["action"] == "opened"
        engine.close_opposing_for_rev_exit.assert_called_once()
        engine.open_trade_from_qualified_alert.assert_called_once()

    @pytest.mark.asyncio
    async def test_engine_exception_sets_skip_reason(self, db):
        """When engine raises exception, trade_skip_reason is written to DB."""
        alert_id, qual_id = await _insert_alert_and_qualification(db)
        engine = AsyncMock()
        engine.open_trade_from_qualified_alert = AsyncMock(
            side_effect=RuntimeError("connection lost")
        )
        subscriber = self._make_subscriber(db, trading_engine=engine)

        result = await subscriber.handle(_make_event(alert_id, qual_id))

        assert result["action"] == "error"
        assert "trade_open_error" in result["reason"]
        skip_reason = await _get_skip_reason(db, alert_id)
        assert skip_reason is not None
        assert "trade_open_error" in skip_reason
        assert "connection lost" in skip_reason
