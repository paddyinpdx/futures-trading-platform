"""
Tests for the HREV ("h"-pattern reversal) companion path in handle_trade_alert.

HREV routes to the same dedicated TTS-only branch as WYCKSWP/QM/3HL
(`_handle_tts_only_display_alert`) — stored with ``publish_event=False`` so it
never publishes TradeAlertStoredEvent / reaches the qualifier — and fires TTS +
push directly. It is a top-tier setup: the indicator stamps ``|P1`` on every fire
(both the "possible" heads-up and the confirm), so both push. The QUIET-HOURS
behavior is the operator's, not the indicator's: the push priority configured for
``trade_alerts.hrev`` decides, so the default (waking) is downgraded to a silent P0
overnight and only all_hours bypasses. TTS speaks the payload LABEL (prepending
direction).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from handlers.alerts import handle_trade_alert

# HREV|TVID|TICKER|DIR|LABEL|PRICE|TF[|P1]
_HREV_POSSIBLE_BULL = "HREV|2607031234|MNQ1!|bullish|possible H pattern forming|20345.25|5|P1"
_HREV_CONFIRM_BEAR = "HREV|2607031234|MNQ1!|bearish|inverted H pattern confirmed|20100|5|P1"
_HREV_NO_PUSH = "HREV|2607031234|MNQ1!|bullish|H pattern confirmed|20360|5"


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


class TestHrevNeverEntersTradePath:
    @pytest.mark.asyncio
    async def test_stored_without_publishing_event(self, harness):
        captured, *_ = harness
        await handle_trade_alert(_HREV_POSSIBLE_BULL, None, "fake_pool", None)
        assert captured["publish_event"] is False
        assert captured["alert"].source == "HREV"
        assert captured["alert"].direction == "bullish"

    @pytest.mark.asyncio
    async def test_result_action_is_stored(self, harness):
        result = await handle_trade_alert(_HREV_POSSIBLE_BULL, None, "fake_pool", None)
        assert result["trade"]["action"] == "stored"


class TestHrevTts:
    @pytest.mark.asyncio
    async def test_speaks_label_with_hook_icon(self, harness):
        _, announce, *_ = harness
        await handle_trade_alert(_HREV_POSSIBLE_BULL, None, "fake_pool", None)
        announce.assert_called_once()
        spoken = announce.call_args.args[0]
        assert spoken.startswith("Bullish possible H pattern forming at MNQ")
        assert announce.call_args.kwargs["icons"] == "🪝"

    @pytest.mark.asyncio
    async def test_disabled_toggle_suppresses_tts_only(self, harness):
        _, announce, tts_enabled, send_push, *_ = harness
        tts_enabled.return_value = False
        await handle_trade_alert(_HREV_POSSIBLE_BULL, None, "fake_pool", None)
        announce.assert_not_called()
        send_push.assert_called_once()


class TestHrevPushP1OnBothStages:
    @pytest.mark.asyncio
    async def test_possible_pushes_p1(self, harness):
        _, _, _, send_push, *_ = harness
        await handle_trade_alert(_HREV_POSSIBLE_BULL, None, "fake_pool", None)
        send_push.assert_called_once()
        args, kwargs = send_push.call_args
        assert kwargs["channel"] == "alerts"
        assert kwargs["priority"] == 1
        assert args[0].startswith("MNQ possible H pattern forming")

    @pytest.mark.asyncio
    async def test_confirm_also_pushes_p1(self, harness):
        _, _, _, send_push, *_ = harness
        await handle_trade_alert(_HREV_CONFIRM_BEAR, None, "fake_pool", None)
        send_push.assert_called_once()
        assert send_push.call_args.kwargs["priority"] == 1

    @pytest.mark.asyncio
    async def test_no_push_token_means_no_push(self, harness):
        """h_push off on the indicator → no |P1 → TTS only, no phone buzz."""
        _, announce, _, send_push, *_ = harness
        await handle_trade_alert(_HREV_NO_PUSH, None, "fake_pool", None)
        announce.assert_called_once()
        send_push.assert_not_called()


class TestHrevQuietHoursIsOperatorConfigured:
    """The regression: the handler used to hardcode ``bypass_quiet_downgrade=True`` for
    every P1 on this path, so an h-pattern buzzed the phone at 3am no matter what the
    operator had configured. The bypass now comes from the event's push priority."""

    @pytest.mark.asyncio
    async def test_waking_priority_does_not_bypass_quiet_window(self, harness):
        _, _, _, send_push, *_ = harness
        await handle_trade_alert(_HREV_POSSIBLE_BULL, None, "fake_pool", None)
        assert send_push.call_args.kwargs["bypass_quiet_downgrade"] is False

    @pytest.mark.asyncio
    async def test_all_hours_priority_bypasses(self, harness):
        _, _, _, send_push, _, push_target = harness
        push_target.return_value = ("alerts", 1, True)
        await handle_trade_alert(_HREV_POSSIBLE_BULL, None, "fake_pool", None)
        assert send_push.call_args.kwargs["bypass_quiet_downgrade"] is True

    @pytest.mark.asyncio
    async def test_push_off_means_no_push(self, harness):
        _, _, _, send_push, _, push_target = harness
        push_target.return_value = None
        await handle_trade_alert(_HREV_POSSIBLE_BULL, None, "fake_pool", None)
        send_push.assert_not_called()


class TestHrevDbBackedIntegration:
    """Real testcontainer DB: assert the Alerts-page row is stored AND that no
    trade / qualification row is ever created (the hard constraint)."""

    @pytest.mark.asyncio
    async def test_stored_in_trade_alerts_no_trade_no_qualification(self, unit_db_pool):
        with (
            patch("handlers.alerts.announce", new=MagicMock()),
            patch("handlers.alerts.tts_enabled", new=AsyncMock(return_value=True)),
            patch("handlers.alerts.push_target", new=AsyncMock(return_value=("alerts", 1, False))),
            patch("services.pushover_service.send_push", new=AsyncMock()),
            patch("services.pushover_service.in_quiet_window", new=MagicMock(return_value=False)),
        ):
            try:
                result = await handle_trade_alert(_HREV_POSSIBLE_BULL, None, unit_db_pool, None)
                assert result["trade"]["action"] == "stored"

                async with unit_db_pool.acquire() as conn:
                    row = await conn.fetchrow(
                        "SELECT source, bias FROM trade_alerts "
                        "WHERE source = 'HREV' AND ticker = 'MNQ'"
                    )
                    assert row is not None, "HREV must appear on the Alerts page"
                    assert row["bias"] == "bullish"

                    trades = await conn.fetchval(
                        "SELECT COUNT(*) FROM keryx_trades WHERE ticker = 'MNQ'"
                    )
                    assert trades == 0, "HREV must never open a trade"

                    quals = await conn.fetchval(
                        "SELECT COUNT(*) FROM trade_alert_qualifications q "
                        "JOIN trade_alerts a ON a.id = q.trade_alert_id "
                        "WHERE a.source = 'HREV'"
                    )
                    assert quals == 0, "HREV must never reach the qualifier"
            finally:
                async with unit_db_pool.acquire() as conn:
                    await conn.execute("DELETE FROM trade_alerts WHERE source = 'HREV'")
