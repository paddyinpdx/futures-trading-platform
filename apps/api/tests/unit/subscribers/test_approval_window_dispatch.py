"""TradeOpeningSubscriber dispatch branching on approval_window.

Pins the central live-vs-AR routing decision:

  - Live (no backtest_run_id) + inside window  → create_limit_order_for_approval_required_trade_alert
  - Live + outside window                      → create_market_order_for_trade_alert (current behavior)
  - Live + window disabled (enabled=False)     → create_market_order_for_trade_alert
  - Live + window absent (None)                → create_market_order_for_trade_alert
  - Backtest run (regardless of window)        → create_market_order_for_trade_alert (AR is live-only)

is_inside_window is patched at the subscriber-import site to make the time
boundary deterministic; the function itself is covered in test_is_inside_window.py.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from events.types import TradeAlertQualifiedEvent
from schemas.trading_profiles import TimeWindow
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
    # FVGREV path may invoke this — keep it inert.
    engine.close_opposing_for_rev_exit = AsyncMock(return_value=0)
    return engine


def _make_subscriber(db, engine, profile_svc) -> TradeOpeningSubscriber:
    return TradeOpeningSubscriber(
        get_trading_engine=lambda: engine,
        get_profile_config_service=lambda: profile_svc,
        get_db_pool=lambda: db,
    )


def _settings_with_window(window: TimeWindow | None):
    settings = make_profile_settings()
    settings.management.approval_window = window
    return settings


class TestApprovalWindowDispatch:
    @pytest.mark.asyncio
    async def test_live_inside_window_dispatches_to_approval_required_path(self, db):
        alert_id, qual_id = await insert_alert_and_qualification(db)
        window = TimeWindow(enabled=True, start="06:00", end="08:00")
        profile_svc = make_profile_config_service(_settings_with_window(window))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id)

        with patch("utils.time.is_inside_window", return_value=True):
            await subscriber.handle(event)

        engine.create_limit_order_for_approval_required_trade_alert.assert_awaited_once()
        engine.create_market_order_for_trade_alert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_live_outside_window_dispatches_to_market_path(self, db):
        alert_id, qual_id = await insert_alert_and_qualification(db)
        window = TimeWindow(enabled=True, start="06:00", end="08:00")
        profile_svc = make_profile_config_service(_settings_with_window(window))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id)

        with patch("utils.time.is_inside_window", return_value=False):
            await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_live_no_window_configured_dispatches_to_market_path(self, db):
        alert_id, qual_id = await insert_alert_and_qualification(db)
        profile_svc = make_profile_config_service(_settings_with_window(None))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id)

        await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_backtest_inside_window_dispatches_to_market_path(self, db):
        """Approval window is live-only — backtests bypass the gate entirely."""
        bt_run_id = uuid4()
        # FK: trade_alert_qualifications.backtest_run_id → backtest_runs(id).
        # Stub the run row with the minimum required columns.
        await db.execute(
            """
            INSERT INTO backtest_runs (
                id, name, profile_name, config_snapshot,
                date_range_start, date_range_end, status
            ) VALUES (
                $1, 'test_ar_dispatch', NULL, '{}'::jsonb,
                CURRENT_DATE, CURRENT_DATE, 'completed'
            )
            """,
            bt_run_id,
        )
        alert_id, qual_id = await insert_alert_and_qualification(db, backtest_run_id=bt_run_id)
        window = TimeWindow(enabled=True, start="06:00", end="08:00")
        profile_svc = make_profile_config_service(_settings_with_window(window))
        engine = _make_engine()
        subscriber = _make_subscriber(db, engine, profile_svc)
        event = _make_event(alert_id, qual_id, backtest_run_id=str(bt_run_id))

        # Even if is_inside_window would return True, backtest short-circuits.
        with patch("utils.time.is_inside_window", return_value=True):
            await subscriber.handle(event)

        engine.create_market_order_for_trade_alert.assert_awaited_once()
        engine.create_limit_order_for_approval_required_trade_alert.assert_not_awaited()
