"""
Tests for the QM companion-notification path in handle_trade_alert.

QM routes to the SAME dedicated TTS-only branch as WYCKSWP
(`_handle_tts_only_display_alert`) — stored with ``publish_event=False`` so it
never publishes TradeAlertStoredEvent / reaches the qualifier — and fires TTS +
push directly. TTS speaks only when a normal (P0) push would be heard (outside
the night-time quiet window). Push always fires: the low TFs land silently at P0,
the high TFs (30m/1H/4H) at the priority the operator configured for
``trade_alerts.qm`` — so overnight buzzing is opt-in (all_hours), not hardcoded.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from handlers.alerts import handle_trade_alert

_QM_LONG_5M = (
    "QM|2606142105|MNQ1!|long|QM long · break|24100|24130|24080|24120|"
    '{"level":24090.0,"head":24050.0,"base":24160.0,"trigger":"break",'
    '"subtype":"qm","entry_mode":"either","tf":"5","gated":false}'
)
_QM_SHORT_1H = (
    "QM|2606142105|MNQ1!|short|QM short · break|24180|24200|24100|24110|"
    '{"level":24190.0,"trigger":"break","subtype":"qm","entry_mode":"either",'
    '"tf":"60","gated":false}'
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


class TestQmNeverEntersTradePath:
    @pytest.mark.asyncio
    async def test_stored_without_publishing_event(self, harness):
        captured, *_ = harness
        await handle_trade_alert(_QM_LONG_5M, None, "fake_pool", None)
        # publish_event=False is what keeps QM off the qualifier/trade path:
        # no TradeAlertStoredEvent is ever published.
        assert captured["publish_event"] is False
        assert captured["alert"].source == "QM"
        assert captured["alert"].direction == "bullish"

    @pytest.mark.asyncio
    async def test_result_action_is_stored(self, harness):
        result = await handle_trade_alert(_QM_LONG_5M, None, "fake_pool", None)
        assert result["trade"]["action"] == "stored"


class TestQmTtsGating:
    @pytest.mark.asyncio
    async def test_speaks_outside_quiet_window(self, harness):
        _, announce, *_ = harness
        await handle_trade_alert(_QM_LONG_5M, None, "fake_pool", None)
        announce.assert_called_once()
        spoken = announce.call_args.args[0]
        assert spoken.startswith("MNQ five minute Bullish Quasimodo at ")
        assert announce.call_args.kwargs["icons"] == "🔄"

    @pytest.mark.asyncio
    async def test_silent_inside_quiet_window_but_still_pushes(self, harness):
        _, announce, _, send_push, qw, _ = harness
        qw.return_value = True
        await handle_trade_alert(_QM_LONG_5M, None, "fake_pool", None)
        announce.assert_not_called()
        # Push is independent of the quiet window — it still fires.
        send_push.assert_called_once()

    @pytest.mark.asyncio
    async def test_disabled_toggle_suppresses_tts_only(self, harness):
        _, announce, tts_enabled, send_push, *_ = harness
        tts_enabled.return_value = False
        await handle_trade_alert(_QM_LONG_5M, None, "fake_pool", None)
        announce.assert_not_called()
        send_push.assert_called_once()


class TestQmPushPriority:
    @pytest.mark.asyncio
    async def test_5m_is_p0_no_bypass(self, harness):
        """A low TF is never buzz-worthy: it lands silently at P0 whatever the
        operator configured, so a 5m QM can't wake anyone."""
        _, _, _, send_push, *_ = harness
        await handle_trade_alert(_QM_LONG_5M, None, "fake_pool", None)
        send_push.assert_called_once()
        kwargs = send_push.call_args.kwargs
        assert kwargs["channel"] == "alerts"
        assert kwargs["priority"] == 0
        assert kwargs["bypass_quiet_downgrade"] is False

    @pytest.mark.asyncio
    async def test_1h_is_p1_and_respects_quiet_window_by_default(self, harness):
        _, _, _, send_push, *_ = harness
        await handle_trade_alert(_QM_SHORT_1H, None, "fake_pool", None)
        send_push.assert_called_once()
        args, kwargs = send_push.call_args
        assert kwargs["priority"] == 1
        assert kwargs["bypass_quiet_downgrade"] is False
        assert args[0] == "Quasimodo 1H — MNQ"

    @pytest.mark.asyncio
    async def test_1h_bypasses_quiet_window_when_configured_all_hours(self, harness):
        _, _, _, send_push, _, push_target = harness
        push_target.return_value = ("alerts", 1, True)
        await handle_trade_alert(_QM_SHORT_1H, None, "fake_pool", None)
        assert send_push.call_args.kwargs["bypass_quiet_downgrade"] is True


class TestQmDbBackedIntegration:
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
                result = await handle_trade_alert(_QM_LONG_5M, None, unit_db_pool, None)
                assert result["trade"]["action"] == "stored"

                async with unit_db_pool.acquire() as conn:
                    row = await conn.fetchrow(
                        "SELECT source, bias FROM trade_alerts "
                        "WHERE source = 'QM' AND ticker = 'MNQ'"
                    )
                    assert row is not None, "QM must appear on the Alerts page"
                    assert row["bias"] == "bullish"

                    trades = await conn.fetchval(
                        "SELECT COUNT(*) FROM keryx_trades WHERE ticker = 'MNQ'"
                    )
                    assert trades == 0, "QM must never open a trade"

                    quals = await conn.fetchval(
                        "SELECT COUNT(*) FROM trade_alert_qualifications q "
                        "JOIN trade_alerts a ON a.id = q.trade_alert_id "
                        "WHERE a.source = 'QM'"
                    )
                    assert quals == 0, "QM must never reach the qualifier"
            finally:
                async with unit_db_pool.acquire() as conn:
                    await conn.execute("DELETE FROM trade_alerts WHERE source = 'QM'")
