"""
Unit tests verifying that TradeOpeningSubscriber passes the active profile's
exit settings to TradeService for both live and backtest trades.

This covers the bug where live trades silently fell back to the system default
profile instead of the active profile for exit settings resolution.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from events.types import TradeAlertQualifiedEvent
from subscribers.alert_subscriber import TradeOpeningSubscriber
from tests.unit.conftest import (
    insert_alert_and_qualification,
    make_profile_config_service,
    make_profile_settings,
)


def _make_event(alert_id: str, qual_id: str, **overrides) -> TradeAlertQualifiedEvent:
    """Create a minimal TradeAlertQualifiedEvent for testing."""
    defaults = {
        "alert_id": alert_id,
        "ticker": "MES",
        "source": "FVGREV",
        "message": "FVGREV|MES|long|6000",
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
    return TradeAlertQualifiedEvent(**defaults)  # type: ignore[arg-type]


class TestTradeOpeningProfileSettings:
    """Verify that the subscriber always passes the active profile's exit settings."""

    def _make_subscriber(
        self, db, trading_engine=None, profile_config_service=None
    ) -> TradeOpeningSubscriber:
        # REV-family alerts always call close_opposing_for_rev_exit, so mock it
        if trading_engine is not None:
            trading_engine.close_opposing_for_rev_exit = AsyncMock(return_value=0)
        return TradeOpeningSubscriber(
            get_trading_engine=lambda: trading_engine,
            get_profile_config_service=lambda: profile_config_service,
            get_db_pool=lambda: db,
        )

    @pytest.mark.asyncio
    async def test_live_trade_uses_active_profile_exit_settings(self, db):
        """Live trades must use exit_settings from the active profile, not system default."""
        alert_id, qual_id = await insert_alert_and_qualification(db)

        settings = make_profile_settings(stop_loss_initial=20.0)
        profile_svc = make_profile_config_service(settings)

        engine = AsyncMock()
        engine.create_market_order_for_trade_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )

        subscriber = self._make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id)  # no backtest_run_id = live

        await subscriber.handle(event)

        # Verify exit_settings_config was passed (not None)
        engine.create_market_order_for_trade_alert.assert_called_once()
        call_kwargs = engine.create_market_order_for_trade_alert.call_args
        exit_config = call_kwargs.kwargs.get("exit_settings_config")

        assert exit_config is not None, "exit_settings_config must not be None for live trades"
        assert exit_config.stop_loss.initial == 20.0

    @pytest.mark.asyncio
    async def test_backtest_trade_uses_active_profile_exit_settings(self, db):
        """Backtest trades must also pass exit_settings_config from the profile."""
        from tests.unit.conftest import insert_backtest_run

        run_id = await insert_backtest_run(db)
        alert_id, qual_id = await insert_alert_and_qualification(
            db, backtest_run_id=uuid4().hex[:8] if False else None
        )
        # Re-insert with backtest_run_id for the qualification
        await db.execute(
            "DELETE FROM trade_alert_qualifications WHERE trade_alert_id = $1",
            __import__("uuid").UUID(alert_id),
        )
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications
                (id, trade_alert_id, qualification_details, backtest_run_id)
            VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb, $3)
            """,
            uuid4(),
            __import__("uuid").UUID(alert_id),
            __import__("uuid").UUID(run_id),
        )

        settings = make_profile_settings(stop_loss_initial=15.0)
        profile_svc = make_profile_config_service(settings)

        engine = AsyncMock()
        engine.create_market_order_for_trade_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )

        subscriber = self._make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, backtest_run_id=run_id)

        await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_called_once()
        call_kwargs = engine.create_market_order_for_trade_alert.call_args
        exit_config = call_kwargs.kwargs.get("exit_settings_config")

        assert exit_config is not None
        assert exit_config.stop_loss.initial == 15.0

    @pytest.mark.asyncio
    async def test_live_trade_exit_settings_include_tighter_stop(self, db):
        """Tighter stop settings from the active profile must be passed through."""
        from schemas.trading_profiles import TighterStopSettings

        alert_id, qual_id = await insert_alert_and_qualification(db)

        settings = make_profile_settings(stop_loss_initial=20.0)
        # Add tighter stop to FVGREV's own exit settings (per-source now).
        settings.qualification.alert_types.fvgrev.exit_settings.stop_loss.tighter = (
            TighterStopSettings(enabled=True, trigger_points=20.0, stop_points=5.0)
        )
        profile_svc = make_profile_config_service(settings)

        engine = AsyncMock()
        engine.create_market_order_for_trade_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )

        subscriber = self._make_subscriber(db, engine, profile_svc)
        await subscriber.handle(_make_event(alert_id, qual_id))

        call_kwargs = engine.create_market_order_for_trade_alert.call_args
        exit_config = call_kwargs.kwargs["exit_settings_config"]

        assert exit_config.stop_loss.tighter.enabled is True
        assert exit_config.stop_loss.tighter.trigger_points == 20.0
        assert exit_config.stop_loss.tighter.stop_points == 5.0

    @pytest.mark.asyncio
    async def test_live_trade_position_config_from_active_profile(self, db):
        """Position config (ticker, quantity) should also come from active profile."""
        alert_id, qual_id = await insert_alert_and_qualification(db)

        settings = make_profile_settings(ticker="MES", quantity=3)
        profile_svc = make_profile_config_service(settings)

        engine = AsyncMock()
        engine.create_market_order_for_trade_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )

        subscriber = self._make_subscriber(db, engine, profile_svc)
        await subscriber.handle(_make_event(alert_id, qual_id))

        call_kwargs = engine.create_market_order_for_trade_alert.call_args
        position_config = call_kwargs.kwargs.get("position_config")

        assert position_config is not None
        assert position_config.ticker == "MES"
        assert position_config.quantity == 3

    @pytest.mark.asyncio
    async def test_no_profile_service_still_calls_engine(self, db):
        """When profile config service is unavailable, engine is still called with None settings."""
        alert_id, qual_id = await insert_alert_and_qualification(db)

        engine = AsyncMock()
        engine.create_market_order_for_trade_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )

        # No profile config service
        subscriber = self._make_subscriber(db, engine, profile_config_service=None)
        await subscriber.handle(_make_event(alert_id, qual_id))

        engine.create_market_order_for_trade_alert.assert_called_once()
        call_kwargs = engine.create_market_order_for_trade_alert.call_args
        # Without profile service, exit_settings_config will be None
        assert call_kwargs.kwargs.get("exit_settings_config") is None
