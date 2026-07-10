"""
Unit tests for LevelCrossSubscriber: approach-within-N-pts detection, side wording,
the configurable proximity band, hysteresis re-arm, stale-level skip, disabled-event
skip, and the backtest guard. Mocks the levels repo + notification prefs — no DB.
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


def _event(price, *, time_context=None, backtest_run_id=None, ticker="MNQ"):
    return PriceUpdatedEvent(
        ticker=ticker,
        price=price,
        timestamp=TS,
        time_context=time_context,
        backtest_run_id=backtest_run_id,
    )


def _row(name, price, display, source="VPL", created=None):
    return {
        "name": name,
        "display_name": display,
        "price": price,
        "source": source,
        "timestamp": created or datetime.now(timezone.utc),
    }


def _rows(price, created=None, name="c_poc", source="VPL", display="Composite POC"):
    return [_row(name, price, display, source=source, created=created)]


def _install(
    monkeypatch,
    events,
    rows,
    within_pts=30.0,
    cooldown_min=0.0,
    cooldown_move_pts=0.0,
    include_price=False,
    confluence_pts=15.0,
    min_confluence=1,
    special_cooldown_min=0.0,
    now_hhmm=(16, 0),
):
    """Wire the module with a fake prefs (given events + proximity band) + fake levels
    repo (returns `rows`). Returns (announce_mock, push_mock). Cooldown + move-bypass
    default off so proximity/hysteresis tests aren't gated by them."""
    monkeypatch.setattr(mod, "_EVAL_INTERVAL_S", 0.0)

    prefs = MagicMock()
    prefs.config = AsyncMock(
        return_value=NotificationsConfig(
            events=events,
            level_cross_within_pts=within_pts,
            level_cross_cooldown_min=cooldown_min,
            level_cross_cooldown_move_pts=cooldown_move_pts,
            level_cross_include_price_in_tts=include_price,
            level_cross_confluence_pts=confluence_pts,
            level_cross_min_confluence=min_confluence,
            level_cross_special_cooldown_min=special_cooldown_min,
        )
    )
    monkeypatch.setattr(mod, "get_notification_preferences", lambda: prefs)
    # Default 16:00 PT sits inside the 15:00-22:00 special window; tests that probe the
    # window boundary override it.
    monkeypatch.setattr(mod, "now_pt", lambda: datetime(2026, 6, 30, *now_hhmm))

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
async def test_approach_from_below_fires_tts(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=True, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(950.0))  # 50 pts away → outside the 30-pt band, no fire
    announce.assert_not_called()
    await sub.handle(_event(990.0))  # within 30, price below level → fire
    announce.assert_called_once()
    assert "approaching Composite POC from below" in announce.call_args[0][0]


@pytest.mark.asyncio
async def test_approach_from_above_fires_and_pushes(monkeypatch):
    announce, push = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=True, push_priority="all_hours")},
        _rows(1000.0),
    )
    sub = _subscriber()
    await sub.handle(_event(1050.0))  # outside band
    await sub.handle(_event(1010.0))  # within 30, price above level → fire
    announce.assert_called_once()
    assert "approaching Composite POC from above" in announce.call_args[0][0]
    push.assert_awaited_once()
    # Routed through the shared dispatch by event id (which resolves channel/priority).
    args = push.call_args[0]
    assert args[0] == "level_cross.poc"
    assert "approaching Composite POC (above)" in args[1]


@pytest.mark.asyncio
async def test_within_pts_config_honored(monkeypatch):
    announce, _ = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=False)},
        _rows(1000.0),
        within_pts=5.0,
    )
    sub = _subscriber()
    await sub.handle(_event(990.0))  # dist 10 > 5-pt band → no fire
    announce.assert_not_called()
    await sub.handle(_event(998.0))  # dist 2 ≤ 5 → fire
    announce.assert_called_once()


@pytest.mark.asyncio
async def test_hysteresis_suppresses_reentry_then_rearms(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=True, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(1050.0))  # outside → no fire
    await sub.handle(_event(1010.0))  # within band → fire (disarm)
    assert announce.call_count == 1
    await sub.handle(_event(995.0))  # still within band, disarmed → suppressed
    assert announce.call_count == 1
    await sub.handle(_event(1045.0))  # dist 45 > 30+10 rearm band → re-arm
    await sub.handle(_event(1010.0))  # within again → fire
    assert announce.call_count == 2


@pytest.mark.asyncio
async def test_cooldown_suppresses_same_level_refire(monkeypatch):
    announce, _ = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=False)},
        _rows(1000.0),
        cooldown_min=5.0,
    )
    clock = {"t": 1000.0}
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock["t"])
    sub = _subscriber()
    await sub.handle(_event(1050.0))  # outside band
    await sub.handle(_event(1010.0))  # fire #1
    assert announce.call_count == 1

    clock["t"] = 1100.0  # +100s, within the 300s cooldown
    await sub.handle(_event(1045.0))  # retreat past rearm band → re-arm
    await sub.handle(_event(1010.0))  # armed + within, but cooldown → suppressed
    assert announce.call_count == 1

    clock["t"] = 1400.0  # +400s from fire #1 → cooldown elapsed
    await sub.handle(_event(1045.0))  # re-arm
    await sub.handle(_event(1010.0))  # fire #2
    assert announce.call_count == 2


@pytest.mark.asyncio
async def test_cooldown_bypassed_when_price_moves_far_enough(monkeypatch):
    # Level at 1000, 30-pt band → in-band prices span up to 60 pts (approach from below
    # vs above). A 50-pt move between fires clears the cooldown even inside its window.
    announce, _ = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=False)},
        _rows(1000.0),
        cooldown_min=5.0,
        cooldown_move_pts=50.0,
    )
    clock = {"t": 1000.0}
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock["t"])
    sub = _subscriber()
    await sub.handle(_event(900.0))  # outside band
    await sub.handle(_event(971.0))  # within, from below → fire #1 (last px 971)
    assert announce.call_count == 1

    clock["t"] = 1100.0  # +100s, inside the 300s cooldown
    await sub.handle(_event(1045.0))  # dist 45 > 40 rearm → re-arm
    await sub.handle(_event(1029.0))  # within, moved |1029-971|=58 ≥ 50 → bypass → fire #2
    assert announce.call_count == 2


@pytest.mark.asyncio
async def test_price_excluded_from_tts_by_default(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=True, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(1050.0))
    await sub.handle(_event(1010.0))
    text = announce.call_args[0][0]
    assert text == "MNQ approaching Composite POC from above"


@pytest.mark.asyncio
async def test_price_included_in_tts_when_enabled(monkeypatch):
    announce, push = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=True)},
        _rows(1000.0),
        include_price=True,
    )
    sub = _subscriber()
    await sub.handle(_event(1050.0))
    await sub.handle(_event(1010.0))
    assert announce.call_args[0][0] == "MNQ approaching Composite POC from above at 1010.00"
    # Push text always carries the price regardless of the TTS toggle.
    assert push.call_args[0][2] == "at 1010.00"


@pytest.mark.asyncio
async def test_stale_level_ignored(monkeypatch):
    announce, _ = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=False)},
        _rows(1000.0, created=datetime.now(timezone.utc) - timedelta(hours=40)),
    )
    sub = _subscriber()
    await sub.handle(_event(1005.0))  # within band but level is 40h stale → skip
    announce.assert_not_called()


@pytest.mark.asyncio
async def test_disabled_event_not_watched(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=False, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(1005.0))
    announce.assert_not_called()


@pytest.mark.asyncio
async def test_backtest_guard(monkeypatch):
    announce, _ = _install(
        monkeypatch, {"level_cross.poc": EventNotify(tts=True, push=False)}, _rows(1000.0)
    )
    sub = _subscriber()
    await sub.handle(_event(1005.0, backtest_run_id="abc"))
    await sub.handle(_event(1005.0, time_context=object()))
    announce.assert_not_called()


_CONFLUENCE_EVENTS = {
    "level_cross.poc": EventNotify(tts=True, push=False),
    "level_cross.vah": EventNotify(tts=True, push=False),
}


@pytest.mark.asyncio
async def test_confluence_groups_nearby_levels(monkeypatch):
    # POC 1000 + VAH 1010 are 10 pts apart (≤ 15 confluence) → one grouped announcement.
    announce, _ = _install(
        monkeypatch,
        _CONFLUENCE_EVENTS,
        [_row("c_poc", 1000.0, "Composite POC"), _row("c_vah", 1010.0, "Composite VAH")],
    )
    sub = _subscriber()
    await sub.handle(_event(1100.0))  # both outside band
    await sub.handle(_event(1005.0))  # both within band → single confluence fire
    announce.assert_called_once()
    text = announce.call_args[0][0]
    assert "confluence of levels from" in text
    assert "Composite POC" in text and "Composite VAH" in text


@pytest.mark.asyncio
async def test_confluence_includes_average_price_when_enabled(monkeypatch):
    announce, _ = _install(
        monkeypatch,
        _CONFLUENCE_EVENTS,
        [_row("c_poc", 1000.0, "Composite POC"), _row("c_vah", 1010.0, "Composite VAH")],
        include_price=True,
    )
    sub = _subscriber()
    await sub.handle(_event(1100.0))
    await sub.handle(_event(998.0))  # below both → "from below"; avg 1000+1010 = 1005.00
    assert (
        announce.call_args[0][0]
        == "MNQ approaching a confluence of levels around 1005.00 from below: "
        "Composite POC, Composite VAH"
    )


@pytest.mark.asyncio
async def test_far_apart_levels_not_grouped(monkeypatch):
    # 1000 + 1025 are 25 pts apart (> 15) → two separate single-level announcements.
    announce, _ = _install(
        monkeypatch,
        _CONFLUENCE_EVENTS,
        [_row("c_poc", 1000.0, "Composite POC"), _row("c_vah", 1025.0, "Composite VAH")],
    )
    sub = _subscriber()
    await sub.handle(_event(1100.0))
    await sub.handle(_event(1012.0))  # dist 12 + 13, both ≤ 30 band → both fire, un-grouped
    assert announce.call_count == 2
    texts = [c[0][0] for c in announce.call_args_list]
    assert all("confluence" not in t for t in texts)


@pytest.mark.asyncio
async def test_confluence_member_cooldown_is_per_level(monkeypatch):
    # Both members fire together, so both get their cooldown stamped. When they re-approach
    # inside the cooldown window they stay suppressed — proving the grouped fire updated each
    # member's _last_fire as if it had fired alone.
    announce, _ = _install(
        monkeypatch,
        _CONFLUENCE_EVENTS,
        [_row("c_poc", 1000.0, "Composite POC"), _row("c_vah", 1010.0, "Composite VAH")],
        cooldown_min=5.0,
    )
    clock = {"t": 1000.0}
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock["t"])
    sub = _subscriber()
    await sub.handle(_event(1100.0))
    await sub.handle(_event(1005.0))  # grouped fire → both stamped
    assert announce.call_count == 1

    clock["t"] = 1100.0  # +100s, inside cooldown
    await sub.handle(_event(1055.0))  # retreat past rearm for POC → re-arm POC
    await sub.handle(_event(1002.0))  # POC back in band but within cooldown → suppressed
    assert announce.call_count == 1


# poc / vah / val are NOT on the always-announce exempt list, so they
# genuinely exercise the min_confluence threshold.
_NONEXEMPT_EVENTS = {
    "level_cross.poc": EventNotify(tts=True, push=False),
    "level_cross.vah": EventNotify(tts=True, push=False),
    "level_cross.val": EventNotify(tts=True, push=False),
}


@pytest.mark.asyncio
async def test_min_confluence_suppresses_lone_level(monkeypatch):
    # Single non-exempt level in band, min_confluence=2 → no announcement (not a confluence).
    announce, _ = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=False)},
        [_row("c_poc", 1000.0, "Composite POC")],
        min_confluence=2,
    )
    sub = _subscriber()
    await sub.handle(_event(1050.0))
    await sub.handle(_event(1010.0))  # lone level → suppressed
    announce.assert_not_called()


@pytest.mark.asyncio
async def test_min_confluence_still_announces_clusters(monkeypatch):
    announce, _ = _install(
        monkeypatch,
        _NONEXEMPT_EVENTS,
        [
            _row("c_poc", 1000.0, "Composite POC"),
            _row("c_vah", 1010.0, "Composite VAH"),
        ],
        min_confluence=2,
    )
    sub = _subscriber()
    await sub.handle(_event(1100.0))
    await sub.handle(_event(1005.0))  # 2-level cluster meets the threshold → announces
    announce.assert_called_once()
    assert "confluence of levels" in announce.call_args[0][0]


@pytest.mark.asyncio
async def test_min_confluence_three_suppresses_two_but_fires_three(monkeypatch):
    announce, _ = _install(
        monkeypatch,
        _NONEXEMPT_EVENTS,
        [
            _row("c_poc", 1000.0, "Composite POC"),
            _row("c_vah", 1008.0, "Composite VAH"),
            _row("c_val", 1016.0, "Composite VAL"),
        ],
        min_confluence=3,
    )
    sub = _subscriber()
    await sub.handle(_event(1100.0))
    await sub.handle(_event(980.0))  # c_poc(20)+c_vah(28) in band; c_val(36) out → 2-cluster
    announce.assert_not_called()  # below threshold of 3 → suppressed
    await sub.handle(_event(1050.0))  # retreat so c_poc/c_vah re-arm
    await sub.handle(_event(1008.0))  # all 3 within band, within 8 pts → 3-cluster fires
    announce.assert_called_once()


@pytest.mark.parametrize(
    ("event", "name", "label"),
    [
        ("level_cross.prior_rth_high", "prior_rth_high", "Prior RTH High"),
        ("level_cross.on_low", "on_low", "Overnight Low"),
    ],
)
@pytest.mark.asyncio
async def test_exempt_level_announces_alone_despite_threshold(monkeypatch, event, name, label):
    # An exempt level (prior-RTH high/low or ON high/low) fires on its own even at min 3.
    announce, _ = _install(
        monkeypatch,
        {event: EventNotify(tts=True, push=False)},
        [_row(name, 1000.0, label, source="KDL")],
        min_confluence=3,
    )
    sub = _subscriber()
    await sub.handle(_event(1050.0))
    await sub.handle(_event(1010.0))  # lone but exempt → announces
    announce.assert_called_once()
    assert label in announce.call_args[0][0]


@pytest.mark.asyncio
async def test_min_confluence_lone_level_still_updates_cooldown(monkeypatch):
    # A suppressed lone (non-exempt) level must still disarm so it doesn't spam later.
    announce, _ = _install(
        monkeypatch,
        {"level_cross.poc": EventNotify(tts=True, push=False)},
        [_row("c_poc", 1000.0, "Composite POC")],
        min_confluence=2,
    )
    sub = _subscriber()
    await sub.handle(_event(1050.0))
    await sub.handle(_event(1010.0))  # lone → suppressed, but disarmed
    announce.assert_not_called()
    assert sub._armed[("MNQ", "c_poc")] is False


# --- Special-case levels (settlement, prior RTH POC) -------------------------------


def _settlement(price=1000.0):
    return [_row("settlement", price, "Settlement", source="KDL")]


_SETTLEMENT_ON = {"level_cross.settlement": EventNotify(tts=True, push=True)}


@pytest.mark.asyncio
async def test_special_level_uses_tight_band_and_fires_alone(monkeypatch):
    # min_confluence=3 would suppress any ordinary lone level; special levels are exempt.
    announce, push = _install(monkeypatch, _SETTLEMENT_ON, _settlement(), min_confluence=3)
    sub = _subscriber()
    await sub.handle(_event(994.0))  # 6 pts away → outside the 5-pt touch band
    announce.assert_not_called()
    await sub.handle(_event(996.0))  # 4 pts away → touch
    announce.assert_called_once()
    assert "Settlement" in announce.call_args[0][0]
    push.assert_awaited_once()


@pytest.mark.asyncio
async def test_special_level_silent_outside_window(monkeypatch):
    announce, push = _install(monkeypatch, _SETTLEMENT_ON, _settlement(), now_hhmm=(14, 59))
    sub = _subscriber()
    await sub.handle(_event(1000.0))  # dead on the level, but before 15:00 PT
    announce.assert_not_called()
    push.assert_not_awaited()


@pytest.mark.asyncio
async def test_special_level_silent_after_window_closes(monkeypatch):
    announce, _ = _install(monkeypatch, _SETTLEMENT_ON, _settlement(), now_hhmm=(22, 0))
    sub = _subscriber()
    await sub.handle(_event(1000.0))
    announce.assert_not_called()


@pytest.mark.asyncio
async def test_out_of_window_touch_does_not_disarm(monkeypatch):
    # Price resting on the level when the window opens must still fire — the out-of-window
    # skip happens before the arm/disarm check, so the level is never silently consumed.
    announce, _ = _install(monkeypatch, _SETTLEMENT_ON, _settlement(), now_hhmm=(14, 59))
    sub = _subscriber()
    await sub.handle(_event(1000.0))
    announce.assert_not_called()
    assert ("MNQ", "settlement") not in sub._armed

    monkeypatch.setattr(mod, "now_pt", lambda: datetime(2026, 6, 30, 15, 0))
    await sub.handle(_event(1000.0))
    announce.assert_called_once()


@pytest.mark.asyncio
async def test_special_band_is_one_point_on_mes(monkeypatch):
    # 5 NQ pts must NOT be scaled by point_scale (0.4 -> 2.0); MES has its own 1.0 field.
    announce, _ = _install(monkeypatch, _SETTLEMENT_ON, _settlement())
    sub = _subscriber()
    await sub.handle(_event(998.0, ticker="MES"))  # 2 pts → would fire under the 0.4x scale
    announce.assert_not_called()
    await sub.handle(_event(999.5, ticker="MES"))  # 0.5 pts → touch
    announce.assert_called_once()


@pytest.mark.asyncio
async def test_special_cooldown_ignores_move_bypass(monkeypatch):
    # cooldown_move_pts would let an ordinary level re-announce after an 8-pt swing.
    # The special hour is absolute, so the second approach stays silent.
    announce, _ = _install(
        monkeypatch,
        _SETTLEMENT_ON,
        _settlement(),
        special_cooldown_min=60.0,
        cooldown_move_pts=5.0,
    )
    sub = _subscriber()
    await sub.handle(_event(996.0))
    announce.assert_called_once()

    await sub.handle(_event(1060.0))  # beyond band + re-arm margin → re-armed
    assert sub._armed[("MNQ", "settlement")] is True

    await sub.handle(_event(1004.0))  # touch again, 8 pts from the last fire price
    announce.assert_called_once()  # still suppressed: no move bypass for special levels


@pytest.mark.asyncio
async def test_prior_rth_poc_is_special(monkeypatch):
    announce, _ = _install(
        monkeypatch,
        {"level_cross.prior_poc": EventNotify(tts=True, push=False)},
        [_row("p_poc", 1000.0, "Prior RTH POC")],
        min_confluence=3,
    )
    sub = _subscriber()
    await sub.handle(_event(990.0))  # 10 pts → outside the 5-pt touch band
    announce.assert_not_called()
    await sub.handle(_event(997.0))
    announce.assert_called_once()
    assert "Prior RTH POC" in announce.call_args[0][0]
