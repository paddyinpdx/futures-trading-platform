"""
Tests for the WYCKSWP companion-notification path in handle_trade_alert.

WYCKSWP routes to a DEDICATED branch (`_handle_tts_only_display_alert`) that stores
with ``publish_event=False`` — so it never publishes TradeAlertStoredEvent and never
reaches the qualifier / trade-opening path — and fires TTS directly. It speaks on every
timeframe (outside the night-time quiet window, when its TTS pref is on) but only PUSHES
when the indicator flags the alert for push (``metadata.push``, stamped for TF ≥ 1H).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from handlers.alerts import handle_trade_alert

_SPRING_5M = (
    "WYCKSWP|2606161205|MNQ1!|long|Spring reclaim|24100|24130|24080|24120|"
    '{"level":24090.0,"subtype":"spring","confirm_mode":"recovery_close",'
    '"terminal":false,"gated":false,"tf":"5"}'
)
# 1H alert carries push=true (the indicator stamps it for TF ≥ 1H).
_TERMINAL_UPTHRUST_1H = (
    "WYCKSWP|2606161205|MNQ1!|short|Terminal upthrust 1H|24100|24180|24090|24110|"
    '{"level":24150.0,"subtype":"terminal","confirm_mode":"recovery_close",'
    '"terminal":true,"gated":false,"tf":"60","push":true}'
)


@pytest.fixture
def harness():
    """Patch the store + notification sinks; default = outside the quiet window,
    push on at the default ``waking`` priority (P1, no quiet-window bypass)."""
    captured: dict = {}

    async def fake_store(alert, **kwargs):
        captured["alert"] = alert
        captured["publish_event"] = kwargs.get("publish_event", True)
        return "fake-id", True

    with (
        patch("handlers.alerts.TradeAlertService") as MockService,
        patch("handlers.alerts.announce", new=MagicMock()) as announce,
        patch("handlers.alerts.tts_enabled", new=AsyncMock(return_value=True)) as tts_enabled,
        patch(
            "handlers.alerts.push_target", new=AsyncMock(return_value=("alerts", 1, False))
        ) as push_target,
        patch("services.pushover_service.send_push", new=AsyncMock()) as send_push,
        patch("services.pushover_service.in_quiet_window", new=MagicMock(return_value=False)) as qw,
    ):
        MockService.return_value.store_trade_alert = AsyncMock(side_effect=fake_store)
        yield captured, announce, tts_enabled, send_push, qw, push_target


class TestWyckswpNeverEntersTradePath:
    @pytest.mark.asyncio
    async def test_stored_without_publishing_event(self, harness):
        captured, *_ = harness
        await handle_trade_alert(_SPRING_5M, None, "fake_pool", None)
        # publish_event=False is what keeps WYCKSWP off the qualifier/trade path:
        # no TradeAlertStoredEvent is ever published.
        assert captured["publish_event"] is False
        assert captured["alert"].source == "WYCKSWP"
        assert captured["alert"].direction == "bullish"

    @pytest.mark.asyncio
    async def test_result_action_is_stored(self, harness):
        result = await handle_trade_alert(_SPRING_5M, None, "fake_pool", None)
        assert result["trade"]["action"] == "stored"


class TestWyckswpTtsGating:
    @pytest.mark.asyncio
    async def test_speaks_outside_quiet_window(self, harness):
        _, announce, *_ = harness
        await handle_trade_alert(_SPRING_5M, None, "fake_pool", None)
        # Price is back-adjusted from a DB rollover offset (env-dependent), so assert the
        # stable shape — the exact spoken string is covered by the notify unit tests.
        announce.assert_called_once()
        spoken = announce.call_args.args[0]
        assert spoken.startswith("MNQ five minute Bullish spring at ")
        assert announce.call_args.kwargs == {"icons": "💥"}

    @pytest.mark.asyncio
    async def test_silent_inside_quiet_window(self, harness):
        _, announce, _, send_push, qw, _ = harness
        qw.return_value = True
        await handle_trade_alert(_SPRING_5M, None, "fake_pool", None)
        announce.assert_not_called()
        # TTS-only and quiet-windowed → nothing is emitted at all (no push either).
        send_push.assert_not_called()

    @pytest.mark.asyncio
    async def test_disabled_toggle_suppresses_tts(self, harness):
        _, announce, tts_enabled, send_push, *_ = harness
        tts_enabled.return_value = False
        await handle_trade_alert(_SPRING_5M, None, "fake_pool", None)
        announce.assert_not_called()
        send_push.assert_not_called()


class TestWyckswpTfGatedPush:
    """WYCKSWP pushes only when the indicator flags it (metadata.push, TF ≥ 1H)."""

    @pytest.mark.asyncio
    async def test_5m_does_not_push(self, harness):
        # 5m alert carries no push flag → TTS only.
        _, _, _, send_push, *_ = harness
        await handle_trade_alert(_SPRING_5M, None, "fake_pool", None)
        send_push.assert_not_called()

    @pytest.mark.asyncio
    async def test_1h_pushes_p1(self, harness):
        _, _, _, send_push, *_ = harness
        await handle_trade_alert(_TERMINAL_UPTHRUST_1H, None, "fake_pool", None)
        send_push.assert_awaited_once()
        # The default (waking) priority: P1 while awake, downgraded to a silent P0
        # inside the quiet window. Only an all_hours setting bypasses.
        assert send_push.call_args.kwargs["priority"] == 1
        assert send_push.call_args.kwargs["bypass_quiet_downgrade"] is False
        title = send_push.call_args.args[0]
        assert "Terminal Upthrust" in title and "1H" in title

    @pytest.mark.asyncio
    async def test_1h_bypasses_quiet_window_when_configured_all_hours(self, harness):
        _, _, _, send_push, _, push_target = harness
        push_target.return_value = ("alerts", 1, True)
        await handle_trade_alert(_TERMINAL_UPTHRUST_1H, None, "fake_pool", None)
        assert send_push.call_args.kwargs["bypass_quiet_downgrade"] is True

    @pytest.mark.asyncio
    async def test_1h_no_push_when_toggle_off(self, harness):
        # Master kill-switch: push toggle off → no push even with the token.
        _, _, _, send_push, _, push_target = harness
        push_target.return_value = None
        await handle_trade_alert(_TERMINAL_UPTHRUST_1H, None, "fake_pool", None)
        send_push.assert_not_called()


class TestWyckswpDbBackedIntegration:
    """Real testcontainer DB: assert the Alerts-page row is stored AND that no
    trade / qualification row is ever created (the hard constraint)."""

    @pytest.mark.asyncio
    async def test_stored_in_trade_alerts_no_trade_no_qualification(self, unit_db_pool):
        with (
            patch("handlers.alerts.announce", new=MagicMock()),
            patch("handlers.alerts.tts_enabled", new=AsyncMock(return_value=True)),
            patch("services.pushover_service.send_push", new=AsyncMock()),
            patch("services.pushover_service.in_quiet_window", new=MagicMock(return_value=False)),
        ):
            try:
                result = await handle_trade_alert(_SPRING_5M, None, unit_db_pool, None)
                assert result["trade"]["action"] == "stored"

                async with unit_db_pool.acquire() as conn:
                    row = await conn.fetchrow(
                        "SELECT source, bias FROM trade_alerts "
                        "WHERE source = 'WYCKSWP' AND ticker = 'MNQ'"
                    )
                    assert row is not None, "WYCKSWP must appear on the Alerts page"
                    assert row["bias"] == "bullish"

                    trades = await conn.fetchval(
                        "SELECT COUNT(*) FROM keryx_trades WHERE ticker = 'MNQ'"
                    )
                    assert trades == 0, "WYCKSWP must never open a trade"

                    quals = await conn.fetchval(
                        "SELECT COUNT(*) FROM trade_alert_qualifications q "
                        "JOIN trade_alerts a ON a.id = q.trade_alert_id "
                        "WHERE a.source = 'WYCKSWP'"
                    )
                    assert quals == 0, "WYCKSWP must never reach the qualifier"
            finally:
                async with unit_db_pool.acquire() as conn:
                    await conn.execute("DELETE FROM trade_alerts WHERE source = 'WYCKSWP'")
