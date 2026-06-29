"""
Unit tests for the manual TV alert P1/P1!/P2 escalation path in handle_trade_alert.

Manual TV alerts (no source) fall through the `not source` branch. A bare "P1",
"P1!", or "P2" token (word-boundary, case-insensitive) escalates the Pushover
notification on the `alerts` channel, and is stripped from the TTS spoken text
and the push body:
  - P1  → priority-1 (silenced during quiet hours).
  - P1! → priority-1 with bypass_quiet_downgrade=True (buzzes even inside the
          asleep window — "push it no matter what").
  - P2  → priority-2 emergency (repeats until acknowledged).
Precedence P2 > P1! > P1 when more than one appears.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from handlers.alerts import handle_trade_alert


@pytest.fixture
def harness():
    """Patch send_push, announce, and tts_enabled; return mocks for inspection."""
    with (
        patch("services.pushover_service.send_push", new=AsyncMock()) as send_push,
        patch("handlers.alerts.announce", new=MagicMock()) as announce,
        patch("handlers.alerts.tts_enabled", new=AsyncMock(return_value=True)) as tts_enabled,
    ):
        yield send_push, announce, tts_enabled


class TestManualAlertP1Escalation:
    @pytest.mark.asyncio
    async def test_no_p1_no_push_tts_unchanged(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Reversal at 6050", None, "fake_pool", None)
        send_push.assert_not_called()
        announce.assert_called_once_with("Reversal at 6050", icons="📌")

    @pytest.mark.asyncio
    async def test_p1_trailing_strips_and_pushes(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Reversal at 6050 P1", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P1 TV Alert",
            message="Reversal at 6050",
            channel="alerts",
            priority=1,
        )

    @pytest.mark.asyncio
    async def test_p1_leading_strips_and_pushes(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("P1 reversal at 6050", None, "fake_pool", None)
        announce.assert_called_once_with("reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P1 TV Alert",
            message="reversal at 6050",
            channel="alerts",
            priority=1,
        )

    @pytest.mark.asyncio
    async def test_p1_case_insensitive(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Reversal at 6050 p1", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        assert send_push.call_count == 1
        assert send_push.call_args.kwargs["priority"] == 1

    @pytest.mark.asyncio
    async def test_word_boundary_does_not_match_p10(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Target P10 hit", None, "fake_pool", None)
        send_push.assert_not_called()
        announce.assert_called_once_with("Target P10 hit", icons="📌")

    @pytest.mark.asyncio
    async def test_word_boundary_does_not_match_tip1(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("TIP1 noise", None, "fake_pool", None)
        send_push.assert_not_called()
        announce.assert_called_once_with("TIP1 noise", icons="📌")

    @pytest.mark.asyncio
    async def test_pending_with_p1_fires_both_pushes(self, harness):
        send_push, announce, _ = harness
        # Avoid "FVGREV" so the existing pending-push branch fires.
        await handle_trade_alert("Pending breakout setup P1", None, "fake_pool", None)
        announce.assert_called_once_with("Pending breakout setup", icons="📌")
        # Pending push (priority default) + P1 push (priority=1)
        assert send_push.call_count == 2
        titles = [c.kwargs["title"] for c in send_push.call_args_list]
        assert "Pending Alert" in titles
        assert "P1 TV Alert" in titles
        for call in send_push.call_args_list:
            assert call.kwargs["message"] == "Pending breakout setup"
            assert call.kwargs["channel"] == "alerts"


class TestManualAlertP2Escalation:
    @pytest.mark.asyncio
    async def test_p2_trailing_strips_and_pushes(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Reversal at 6050 P2", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P2 TV Alert",
            message="Reversal at 6050",
            channel="alerts",
            priority=2,
        )

    @pytest.mark.asyncio
    async def test_p2_case_insensitive(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Reversal at 6050 p2", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        assert send_push.call_count == 1
        assert send_push.call_args.kwargs["priority"] == 2

    @pytest.mark.asyncio
    async def test_word_boundary_does_not_match_p20(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Target P20 hit", None, "fake_pool", None)
        send_push.assert_not_called()
        announce.assert_called_once_with("Target P20 hit", icons="📌")

    @pytest.mark.asyncio
    async def test_p2_outranks_p1_single_push(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("P1 P2 reversal at 6050", None, "fake_pool", None)
        # Both tokens stripped; only the P2 (emergency) push fires.
        announce.assert_called_once_with("reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P2 TV Alert",
            message="reversal at 6050",
            channel="alerts",
            priority=2,
        )

    @pytest.mark.asyncio
    async def test_pending_with_p2_fires_both_pushes(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Pending breakout setup P2", None, "fake_pool", None)
        announce.assert_called_once_with("Pending breakout setup", icons="📌")
        assert send_push.call_count == 2
        titles = [c.kwargs["title"] for c in send_push.call_args_list]
        assert "Pending Alert" in titles
        assert "P2 TV Alert" in titles
        for call in send_push.call_args_list:
            assert call.kwargs["message"] == "Pending breakout setup"
            assert call.kwargs["channel"] == "alerts"


class TestManualAlertP1BypassEscalation:
    @pytest.mark.asyncio
    async def test_p1_bang_trailing_strips_and_bypasses(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Reversal at 6050 P1!", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P1! TV Alert",
            message="Reversal at 6050",
            channel="alerts",
            priority=1,
            bypass_quiet_downgrade=True,
        )

    @pytest.mark.asyncio
    async def test_p1_bang_leading_strips_and_bypasses(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("P1! reversal at 6050", None, "fake_pool", None)
        announce.assert_called_once_with("reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P1! TV Alert",
            message="reversal at 6050",
            channel="alerts",
            priority=1,
            bypass_quiet_downgrade=True,
        )

    @pytest.mark.asyncio
    async def test_p1_bang_case_insensitive(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("Reversal p1! now", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal now", icons="📌")
        assert send_push.call_count == 1
        assert send_push.call_args.kwargs["priority"] == 1
        assert send_push.call_args.kwargs["bypass_quiet_downgrade"] is True

    @pytest.mark.asyncio
    async def test_plain_p1_does_not_bypass(self, harness):
        send_push, _, _ = harness
        await handle_trade_alert("Reversal at 6050 P1", None, "fake_pool", None)
        send_push.assert_called_once()
        assert "bypass_quiet_downgrade" not in send_push.call_args.kwargs

    @pytest.mark.asyncio
    async def test_p1_bang_outranks_plain_p1(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("P1 P1! reversal at 6050", None, "fake_pool", None)
        announce.assert_called_once_with("reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P1! TV Alert",
            message="reversal at 6050",
            channel="alerts",
            priority=1,
            bypass_quiet_downgrade=True,
        )

    @pytest.mark.asyncio
    async def test_p2_outranks_p1_bang(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("P1! P2 reversal at 6050", None, "fake_pool", None)
        announce.assert_called_once_with("reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P2 TV Alert",
            message="reversal at 6050",
            channel="alerts",
            priority=2,
        )


class TestPlainTextLevelKeywordRegression:
    """A plain-text indicator alert whose text happens to contain a level keyword
    ('approaching', 'bounced', 'broke above', …) must stay a sourceless manual TV alert
    and get TTS — NOT be stamped with a source and shunted to the silent proximity store.

    rolling-vwap.pine's σ / VWAP 'approaching' heads-ups were lost exactly this way: the
    parser matched 'approaching' → pattern_type 'level_approach' → source 'KDL', so the
    handler skipped the manual-TTS branch and stored them in level_alerts with no TTS.
    """

    @pytest.mark.parametrize(
        "msg",
        [
            "MNQ approaching daily VWAP",
            "MNQ approaching +2 sigma",
            "ES bounced off VAL",
            "MNQ broke above POC",
            "MNQ reclaimed weekly VWAP",
        ],
    )
    def test_parser_keeps_plaintext_level_keyword_sourceless(self, msg):
        from services.alerts._parser import parse_trade_alert

        assert parse_trade_alert(msg)["source"] is None

    @pytest.mark.asyncio
    async def test_vwap_approaching_announced(self, harness):
        send_push, announce, _ = harness
        await handle_trade_alert("MNQ approaching daily VWAP", None, "fake_pool", None)
        # source stays None → manual-alert branch → TTS. (There is no proximity store to
        # fall into anymore; it was removed.)
        announce.assert_called_once_with("MNQ approaching daily VWAP", icons="📌")
        send_push.assert_not_called()
