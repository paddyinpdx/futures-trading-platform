"""
Unit tests for NotificationPreferences: default-fill, fail-open, and push_target
resolution. No DB (get_db_pool returns None → default config).
"""

import time

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

import services.notification_preferences as np
from schemas.notifications import EventNotify, NotificationsConfig
from services.notification_preferences import NotificationPreferences


@pytest.mark.asyncio
async def test_class_defaults_without_db():
    prefs = NotificationPreferences(lambda: None)
    assert await prefs.tts_enabled("trade_alerts.fvgrev") is True
    assert await prefs.push_enabled("trade_alerts.fvgrev") is False
    # WYCKSWP push on by default (alerts, P1), lifecycle.opens push on (trades, P1).
    assert await prefs.push_target("trade_alerts.wyckswp") == ("alerts", 1, False)
    assert await prefs.push_target("lifecycle.opens") == ("trades", 1, False)


@pytest.mark.asyncio
async def test_push_target_respects_priority_and_channel():
    prefs = NotificationPreferences(lambda: None)
    prefs._cache = NotificationsConfig(
        events={
            "trade_alerts.conf": EventNotify(tts=True, push=True, push_priority="critical"),
            "market.gaps": EventNotify(tts=True, push=True, push_priority="all_hours"),
        }
    )
    prefs._cache_loaded_at = time.monotonic()
    assert await prefs.push_target("trade_alerts.conf") == ("alerts", 2, False)
    assert await prefs.push_target("market.gaps") == ("alerts", 1, True)


@pytest.mark.asyncio
async def test_unknown_event_fails_open_tts_closed_push():
    prefs = NotificationPreferences(lambda: None)
    # A brand-new trade-alert source not in the registry still speaks, never pushes.
    assert await prefs.tts_enabled("trade_alerts.brandnew") is True
    assert await prefs.push_enabled("trade_alerts.brandnew") is False
    assert await prefs.push_target("trade_alerts.brandnew") is None


@pytest.mark.asyncio
async def test_module_helpers_failopen_when_uninitialized(monkeypatch):
    monkeypatch.setattr(np, "_instance", None)
    assert await np.tts_enabled("trade_alerts.fvgrev") is True
    assert await np.push_enabled("trade_alerts.fvgrev") is False
    # Known push-on default resolves even without a singleton.
    assert await np.push_target("lifecycle.opens") == ("trades", 1, False)
    assert await np.push_target("market.gaps") is None
