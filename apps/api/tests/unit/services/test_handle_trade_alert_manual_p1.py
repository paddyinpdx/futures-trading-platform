"""
Unit tests for the manual TV alert P1 escalation path in handle_trade_alert.

Manual TV alerts (no source) fall through the `not source` branch. The "P1"
token (word-boundary, case-insensitive) escalates to a priority-1 Pushover
notification on the `alerts` channel, and is stripped from the TTS spoken
text and the push body.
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
