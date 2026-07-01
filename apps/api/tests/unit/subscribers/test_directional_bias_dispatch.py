"""TradeOpeningSubscriber dispatch branching on management.directional_bias.

Directional bias is a live-only tactical control:

  - Live + side=block            → skip (counter_bias) + TTS + push, no order
  - Live + side=approval         → create_limit_order_for_approval_required_trade_alert
  - Live + side=auto / disabled  → create_market_order_for_trade_alert (unchanged)
  - Backtest (any policy)        → create_market_order_for_trade_alert, NO TTS/push

Only the directional-bias block announces — every other skip path stays silent.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from events.types import TradeAlertQualifiedEvent
from schemas.trading_profiles import DirectionalBias
from subscribers.alert_subscriber import TradeOpeningSubscriber
from tests.unit.conftest import (
    insert_alert_and_qualification,
    make_profile_config_service,
    make_profile_settings,
)


def _make_event(alert_id: str, qual_id: str, **overrides) -> TradeAlertQualifiedEvent:
    defaults = {
        "alert_id": alert_id,
        "ticker": "MES",
        "source": "FVGREV",
        "message": "FVGREV|MES|short|6000",
        "direction": "short",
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


def _make_engine() -> AsyncMock:
    engine = AsyncMock()
    engine.create_market_order_for_trade_alert = AsyncMock(
        return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
    )
    engine.create_limit_order_for_approval_required_trade_alert = AsyncMock(
        return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
    )
    engine.close_opposing_for_rev_exit = AsyncMock(return_value=0)
    return engine


def _make_subscriber(db, engine, profile_svc) -> TradeOpeningSubscriber:
    return TradeOpeningSubscriber(
        get_trading_engine=lambda: engine,
        get_profile_config_service=lambda: profile_svc,
        get_db_pool=lambda: db,
    )


def _settings_with_bias(bias: DirectionalBias | None):
    settings = make_profile_settings()
    settings.management.directional_bias = bias
    return settings


class TestDirectionalBiasDispatch:
    @pytest.mark.asyncio
    async def test_live_block_skips_and_announces(self, db):
        alert_id, qual_id = await insert_alert_and_qualification(db)
        bias = DirectionalBias(enabled=True, long="auto", short="block")
        profile_svc = make_profile_config_service(_settings_with_bias(bias))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, direction="short")

        announce = MagicMock()
        send_push = AsyncMock()
        with (
            patch("services.tts_service.announce", announce),
            patch("services.pushover_service.send_push", send_push),
            patch("services.notification_preferences.tts_enabled", AsyncMock(return_value=True)),
        ):
            result = await subscriber.handle(event)

        assert result["action"] == "skip"
        assert result["reason"] == "counter_bias"
        engine.create_market_order_for_trade_alert.assert_not_awaited()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()
        announce.assert_called_once()
        send_push.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_live_approval_routes_to_approval_required_path(self, db):
        alert_id, qual_id = await insert_alert_and_qualification(db)
        bias = DirectionalBias(enabled=True, long="auto", short="approval")
        profile_svc = make_profile_config_service(_settings_with_bias(bias))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, direction="short")

        await subscriber.handle(event)

        engine.create_limit_order_for_approval_required_trade_alert.assert_awaited_once()
        engine.create_market_order_for_trade_alert.assert_not_awaited()
        _, kwargs = engine.create_limit_order_for_approval_required_trade_alert.call_args
        assert kwargs["approval_reasons"] == ["bias"]

    @pytest.mark.asyncio
    async def test_favored_direction_unaffected(self, db):
        """short=block must not touch a long alert (long=auto)."""
        alert_id, qual_id = await insert_alert_and_qualification(db)
        bias = DirectionalBias(enabled=True, long="auto", short="block")
        profile_svc = make_profile_config_service(_settings_with_bias(bias))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, direction="long")

        announce = MagicMock()
        send_push = AsyncMock()
        with (
            patch("services.tts_service.announce", announce),
            patch("services.pushover_service.send_push", send_push),
            patch("services.notification_preferences.tts_enabled", AsyncMock(return_value=True)),
        ):
            await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()
        announce.assert_not_called()
        send_push.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_disabled_bias_dispatches_to_market_path(self, db):
        alert_id, qual_id = await insert_alert_and_qualification(db)
        bias = DirectionalBias(enabled=False, long="auto", short="block")
        profile_svc = make_profile_config_service(_settings_with_bias(bias))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, direction="short")

        await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_backtest_ignores_bias_and_stays_silent(self, db):
        bt_run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (
                id, name, profile_name, config_snapshot,
                date_range_start, date_range_end, status
            ) VALUES (
                $1, 'test_bias_dispatch', NULL, '{}'::jsonb,
                CURRENT_DATE, CURRENT_DATE, 'completed'
            )
            """,
            bt_run_id,
        )
        alert_id, qual_id = await insert_alert_and_qualification(db, backtest_run_id=bt_run_id)
        bias = DirectionalBias(enabled=True, long="auto", short="block")
        profile_svc = make_profile_config_service(_settings_with_bias(bias))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, direction="short", backtest_run_id=str(bt_run_id))

        announce = MagicMock()
        send_push = AsyncMock()
        with (
            patch("services.tts_service.announce", announce),
            patch("services.pushover_service.send_push", send_push),
            patch("services.notification_preferences.tts_enabled", AsyncMock(return_value=True)),
        ):
            await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()
        announce.assert_not_called()
        send_push.assert_not_awaited()
