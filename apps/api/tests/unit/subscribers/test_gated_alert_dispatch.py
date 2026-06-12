"""TradeOpeningSubscriber dispatch branching on indicator `gated` alerts.

Pins the routing for trade alerts the indicator flagged as gated
(``metadata.gated`` — the on-chart yellow-triangle verdict), the companion to
test_approval_window_dispatch.py:

  - Live + gated (any FVG* source)            → create_limit_order_for_approval_required_trade_alert
                                                 (independent of the approval_window time gate)
  - Live + ungated + outside window           → create_market_order_for_trade_alert
  - Backtest + gated + disallow (default)      → SKIP, trade_skip_reason='indicator_gated', no engine call
  - Backtest + gated + allow (flag off)        → create_market_order_for_trade_alert (gated-vs-ungated A/B)
  - Backtest + ungated                         → create_market_order_for_trade_alert

The backtest-skip test asserts the real `trade_skip_reason` row written to the
test DB — not merely that the engine mocks went uncalled — so it fails if the
skip path stops persisting the reason.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from events.types import TradeAlertQualifiedEvent
from schemas.trading_profiles import ProfileSettings, TimeWindow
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
        "metadata": None,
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


def _settings(*, disallow_gated: bool = True, window: TimeWindow | None = None) -> ProfileSettings:
    settings = make_profile_settings()
    settings.management.disallow_gated_trade_alerts = disallow_gated
    settings.management.approval_window = window
    return settings


async def _insert_bt_run(db, bt_run_id: UUID) -> None:
    """Stub a backtest_runs row so the qualification FK resolves."""
    await db.execute(
        """
        INSERT INTO backtest_runs (
            id, name, profile_name, config_snapshot,
            date_range_start, date_range_end, status
        ) VALUES (
            $1, 'test_gated_dispatch', NULL, '{}'::jsonb,
            CURRENT_DATE, CURRENT_DATE, 'completed'
        )
        """,
        bt_run_id,
    )


class TestLiveGatedDispatch:
    @pytest.mark.asyncio
    async def test_live_gated_outside_window_routes_to_approval_required(self, db):
        """A gated FVGREV alert requires approval even with no approval window set."""
        alert_id, qual_id = await insert_alert_and_qualification(db)
        profile_svc = make_profile_config_service(_settings(window=None))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, metadata={"gated": True})

        await subscriber.handle(event)

        engine.create_limit_order_for_approval_required_trade_alert.assert_awaited_once()
        engine.create_market_order_for_trade_alert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_live_gated_fvgcbo_routes_to_approval_required(self, db):
        """The gated→approval route is source-agnostic: an FVGCBO carrying
        metadata.gated routes to approval-required just like FVGREV."""
        alert_id, qual_id = await insert_alert_and_qualification(db, source="FVGCBO")
        profile_svc = make_profile_config_service(_settings(window=None))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, source="FVGCBO", metadata={"gated": True})

        await subscriber.handle(event)

        engine.create_limit_order_for_approval_required_trade_alert.assert_awaited_once()
        engine.create_market_order_for_trade_alert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_live_ungated_outside_window_routes_to_market(self, db):
        """Control: an ungated alert outside any window still opens at market."""
        alert_id, qual_id = await insert_alert_and_qualification(db)
        profile_svc = make_profile_config_service(_settings(window=None))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, metadata={"gated": False})

        await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_live_gated_inside_window_still_approval_required(self, db):
        """gated + inside the approval window both demand approval — the two
        triggers overlap without double-dispatch."""
        alert_id, qual_id = await insert_alert_and_qualification(db)
        window = TimeWindow(enabled=True, start="06:00", end="08:00")
        profile_svc = make_profile_config_service(_settings(window=window))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, metadata={"gated": True})

        with patch("utils.time.is_inside_window", return_value=True):
            await subscriber.handle(event)

        engine.create_limit_order_for_approval_required_trade_alert.assert_awaited_once()
        engine.create_market_order_for_trade_alert.assert_not_awaited()


class TestBacktestGatedDispatch:
    @pytest.mark.asyncio
    async def test_backtest_gated_disallow_default_skips(self, db):
        """Default (disallow=True): a gated alert is skipped in backtest with
        trade_skip_reason='indicator_gated' and neither order path is invoked."""
        bt_run_id = uuid4()
        await _insert_bt_run(db, bt_run_id)
        alert_id, qual_id = await insert_alert_and_qualification(db, backtest_run_id=bt_run_id)
        profile_svc = make_profile_config_service(_settings(disallow_gated=True))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(
            alert_id, qual_id, metadata={"gated": True}, backtest_run_id=str(bt_run_id)
        )

        result = await subscriber.handle(event)

        assert result["action"] == "skip"
        assert result["reason"] == "indicator_gated"
        engine.create_market_order_for_trade_alert.assert_not_awaited()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()

        persisted = await db.fetchval(
            """
            SELECT trade_skip_reason FROM trade_alert_qualifications
            WHERE trade_alert_id = $1 AND backtest_run_id = $2
            """,
            UUID(alert_id),
            bt_run_id,
        )
        assert persisted == "indicator_gated"

    @pytest.mark.asyncio
    async def test_backtest_gated_allow_opens_market(self, db):
        """Research mode (disallow=False): a gated alert opens at market so its
        quality can be measured against ungated alerts."""
        bt_run_id = uuid4()
        await _insert_bt_run(db, bt_run_id)
        alert_id, qual_id = await insert_alert_and_qualification(db, backtest_run_id=bt_run_id)
        profile_svc = make_profile_config_service(_settings(disallow_gated=False))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(
            alert_id, qual_id, metadata={"gated": True}, backtest_run_id=str(bt_run_id)
        )

        await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_backtest_ungated_opens_market(self, db):
        """Control: an ungated backtest alert opens at market regardless of the
        disallow flag."""
        bt_run_id = uuid4()
        await _insert_bt_run(db, bt_run_id)
        alert_id, qual_id = await insert_alert_and_qualification(db, backtest_run_id=bt_run_id)
        profile_svc = make_profile_config_service(_settings(disallow_gated=True))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(
            alert_id, qual_id, metadata={"gated": False}, backtest_run_id=str(bt_run_id)
        )

        await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()


class TestManagementSettingsDefault:
    def test_old_shape_profile_defaults_disallow_gated(self):
        """A stored profile JSONB predating this field (no disallow_gated key)
        still validates and defaults the gate ON. extra=forbid rejects EXTRA
        keys, not MISSING ones, so no strip validator is needed."""
        from schemas.trading_profiles import ManagementSettings

        management = ManagementSettings.model_validate({"max_open_contracts_rth": 3})
        assert management.disallow_gated_trade_alerts is True
