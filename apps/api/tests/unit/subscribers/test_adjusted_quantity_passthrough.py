"""
Unit test for TradeOpeningSubscriber preserving qualification.adjusted_quantity
when rebuilding the TradeAlertQualificationResult from the event payload.

Regression: prior to the fix, adjusted_quantity (set by Stage 9 of
_qualification.py to reduce qty for overnight-cap compliance) was dropped
during event deserialization, causing overnight trades to silently open at
the full profile position quantity and violate max_open_contracts_overnight.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from events.types import TradeAlertQualifiedEvent
from subscribers.alert_subscriber import TradeOpeningSubscriber
from tests.unit.conftest import insert_alert_and_qualification


def _make_event(alert_id: str, qual_id: str, qual_details: dict) -> TradeAlertQualifiedEvent:
    return TradeAlertQualifiedEvent(
        alert_id=alert_id,
        ticker="MES",
        source="REV",
        message="REV|MES|long|6000",
        direction="long",
        price=6000.0,
        icons="",
        timestamp=datetime.now(timezone.utc),
        trade_alert_qualification_id=qual_id,
        qualification_details=qual_details,
        qualification_tags=[],
        trade_opened=False,
        trade_id=None,
        time_context=None,
        backtest_run_id=None,
    )


class TestAdjustedQuantityPassthrough:
    """The subscriber must forward qualification.adjusted_quantity to trade creation."""

    def _make_subscriber(self, db, engine):
        engine.close_opposing_for_rev_exit = AsyncMock(return_value=0)
        return TradeOpeningSubscriber(
            get_trading_engine=lambda: engine,
            get_profile_config_service=lambda: None,
            get_db_pool=lambda: db,
        )

    @pytest.mark.asyncio
    async def test_adjusted_quantity_is_forwarded_to_engine(self, db):
        """qualification_details.adjusted_quantity=3 must reach the trading engine."""
        alert_id, qual_id = await insert_alert_and_qualification(db, source="REV")

        engine = AsyncMock()
        engine.create_market_order_for_trade_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )
        subscriber = self._make_subscriber(db, engine)

        event = _make_event(
            alert_id,
            qual_id,
            {"action": "trade", "tags": [], "adjusted_quantity": 3},
        )
        await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        call_kwargs = engine.create_market_order_for_trade_alert.call_args.kwargs
        qr = call_kwargs.get("qualification_result")
        assert qr is not None
        assert qr.adjusted_quantity == 3

    @pytest.mark.asyncio
    async def test_missing_adjusted_quantity_yields_none(self, db):
        """Backward-compat: events without adjusted_quantity produce None (no clamp)."""
        alert_id, qual_id = await insert_alert_and_qualification(db, source="REV")

        engine = AsyncMock()
        engine.create_market_order_for_trade_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )
        subscriber = self._make_subscriber(db, engine)

        event = _make_event(alert_id, qual_id, {"action": "trade", "tags": []})
        await subscriber.handle(event)

        qr = engine.create_market_order_for_trade_alert.call_args.kwargs.get("qualification_result")
        assert qr is not None
        assert qr.adjusted_quantity is None
