"""
Unit tests for LevelCrossSubscriber: straddle detection, direction wording,
hysteresis re-arm, stale-level skip, disabled-event skip, and the backtest guard.
Mocks the levels repo + notification prefs — no DB.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

import subscribers.level_cross_subscriber as mod
from events.types import PriceUpdatedEvent
from schemas.notifications import EventNotify, NotificationsConfig
from subscribers.level_cross_subscriber import LevelCrossSubscriber

TS = datetime(2026, 6, 30, 18, 0, tzinfo=timezone.utc)


def _event(price, *, time_context=None, backtest_run_id=None):
    return PriceUpdatedEvent(
        ticker="MNQ",
        price=price,
        timestamp=TS,
        time_context=time_context,
        backtest_run_id=backtest_run_id,
    )


def _rows(price, created=None, name="poc", source="VPL", display="Point of Control"):
    return [
        {
            "name": name,
            "display_name": display,
            "price": price,
            "source": source,
            "timestamp": created or datetime.now(timezone.utc),
        }
    ]


def _install(monkeypatch, events, rows):
    """Wire the module with a fake prefs (given events enabled) + fake levels repo
    (returns `rows`). Returns (announce_mock, push_mock)."""
    monkeypatch.setattr(mod, "_EVAL_INTERVAL_S", 0.0)

    prefs = MagicMock()
    prefs.config = AsyncMock(return_value=NotificationsConfig(events=events))
    monkeypatch.setattr(mod, "get_notification_preferences", lambda: prefs)

    repo = MagicMock()
    repo.get_levels_near_price = AsyncMock(return_value=rows)
    monkeypatch.setattr(mod, "LevelRepository", lambda pool: repo)

    announce = MagicMock()
    push = AsyncMock()
    monkeypatch.setattr(mod, "announce", announce)
    monkeypatch.setattr(mod, "send_event_push", push)
    return announce, push


def _subscriber():
    return LevelCrossSubscriber(get_db_pool=lambda: object())


@pytest.mark.asyncio
async def test_cross_above_fires_tts(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=True, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(990.0))  # prime last price, below level
    announce.assert_not_called()
    await sub.handle(_event(1010.0))  # cross up through 1000
    announce.assert_called_once()
    assert "crossing above Point of Control" in announce.call_args[0][0]


@pytest.mark.asyncio
async def test_cross_below_fires_and_pushes(monkeypatch):
    announce, push = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=True, push_priority="all_hours")},
        _rows(1000.0),
    )
    sub = _subscriber()
    await sub.handle(_event(1010.0))
    await sub.handle(_event(990.0))
    announce.assert_called_once()
    assert "crossing below" in announce.call_args[0][0]
    push.assert_awaited_once()
    # Routed through the shared dispatch by event id (which resolves channel/priority).
    args = push.call_args[0]
    assert args[0] == "level_cross.poc"
    assert "crossed below" in args[1]


@pytest.mark.asyncio
async def test_hysteresis_suppresses_immediate_recross(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=True, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(990.0))
    await sub.handle(_event(1005.0))  # cross up → fire (armed)
    assert announce.call_count == 1
    await sub.handle(_event(998.0))  # recross down within rearm band → suppressed
    assert announce.call_count == 1


@pytest.mark.asyncio
async def test_stale_level_ignored(monkeypatch):
    announce, _ = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=False)},
        _rows(1000.0, created=datetime.now(timezone.utc) - timedelta(hours=40)),
    )
    sub = _subscriber()
    await sub.handle(_event(990.0))
    await sub.handle(_event(1010.0))
    announce.assert_not_called()


@pytest.mark.asyncio
async def test_disabled_event_not_watched(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=False, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(990.0))
    await sub.handle(_event(1010.0))
    announce.assert_not_called()


@pytest.mark.asyncio
async def test_backtest_guard(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=True, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(990.0, backtest_run_id="abc"))
    await sub.handle(_event(1010.0, time_context=object()))
    announce.assert_not_called()
