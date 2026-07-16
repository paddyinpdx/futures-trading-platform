"""
Unit tests for the manual TV alert push model in handle_trade_alert.

Manual TV alerts (no source) fall through the `not source` branch. Push model:
  * The Notifications-tab manual toggle + priority dropdown are the DEFAULT for
    every manual alert. With no token and the toggle on, the alert pushes at the
    configured priority; with the toggle off it does not push.
  * A bare "P1", "P1!", or "P2" token (word-boundary, case-insensitive) OVERRIDES
    the default — it always pushes at that priority, even when the toggle is off,
    and is stripped from the TTS text and push body:
      - P1  → priority-1 (silenced during quiet hours).
      - P1! → priority-1 with bypass_quiet_downgrade=True (buzzes even asleep).
      - P2  → priority-2 emergency (repeats until acknowledged).
    Precedence P2 > P1! > P1 when more than one appears.
  * Reversal-pending alerts ("Pending " + FVGREV/HTFPVTSWP/LRCTAG) stay TTS-only
    unless explicitly tokened — their pending cadence would otherwise spam the phone.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from handlers.alerts import handle_trade_alert

_TOGGLE_ON = ("alerts", 1, False)  # push on, "waking" (the manual default)
_TOGGLE_OFF = None


@pytest.fixture
def harness():
    """Patch send_push, announce, tts_enabled, and push_target. Returns the mocks;
    push_target defaults to the manual toggle ON at waking priority — set
    ``push_target.return_value = _TOGGLE_OFF`` to simulate the toggle off."""
    with (
        patch("services.pushover_service.send_push", new=AsyncMock()) as send_push,
        patch("handlers.alerts.announce", new=MagicMock()) as announce,
        patch("handlers.alerts.tts_enabled", new=AsyncMock(return_value=True)) as tts_enabled,
        patch("handlers.alerts.push_target", new=AsyncMock(return_value=_TOGGLE_ON)) as push_target,
    ):
        yield send_push, announce, tts_enabled, push_target


class TestTokenOverridesToggle:
    """A P1/P1!/P2 token pushes even when the manual push toggle is OFF."""

    @pytest.mark.asyncio
    async def test_p1_pushes_when_toggle_off(self, harness):
        send_push, _, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("Reversal at 6050 P1", None, "fake_pool", None)
        send_push.assert_called_once_with(
            title="P1 TV Alert", message="Reversal at 6050", channel="alerts", priority=1
        )

    @pytest.mark.asyncio
    async def test_p1_bang_pushes_when_toggle_off(self, harness):
        send_push, _, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("Reversal at 6050 P1!", None, "fake_pool", None)
        send_push.assert_called_once_with(
            title="P1! TV Alert",
            message="Reversal at 6050",
            channel="alerts",
            priority=1,
            bypass_quiet_downgrade=True,
        )

    @pytest.mark.asyncio
    async def test_p2_pushes_when_toggle_off(self, harness):
        send_push, _, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("Reversal at 6050 P2", None, "fake_pool", None)
        send_push.assert_called_once_with(
            title="P2 TV Alert", message="Reversal at 6050", channel="alerts", priority=2
        )


class TestTokenParsing:
    """Token detection, stripping, and precedence (independent of the toggle)."""

    @pytest.mark.asyncio
    async def test_p1_trailing_strips_and_pushes(self, harness):
        send_push, announce, _, _ = harness
        await handle_trade_alert("Reversal at 6050 P1", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P1 TV Alert", message="Reversal at 6050", channel="alerts", priority=1
        )

    @pytest.mark.asyncio
    async def test_p1_leading_strips_and_pushes(self, harness):
        send_push, announce, _, _ = harness
        await handle_trade_alert("P1 reversal at 6050", None, "fake_pool", None)
        announce.assert_called_once_with("reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P1 TV Alert", message="reversal at 6050", channel="alerts", priority=1
        )

    @pytest.mark.asyncio
    async def test_p1_case_insensitive(self, harness):
        send_push, announce, _, _ = harness
        await handle_trade_alert("Reversal at 6050 p1", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        assert send_push.call_count == 1
        assert send_push.call_args.kwargs["priority"] == 1

    @pytest.mark.asyncio
    async def test_p2_trailing_strips_and_pushes(self, harness):
        send_push, announce, _, _ = harness
        await handle_trade_alert("Reversal at 6050 P2", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P2 TV Alert", message="Reversal at 6050", channel="alerts", priority=2
        )

    @pytest.mark.asyncio
    async def test_p1_bang_trailing_strips_and_bypasses(self, harness):
        send_push, announce, _, _ = harness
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
    async def test_plain_p1_does_not_bypass(self, harness):
        send_push, _, _, _ = harness
        await handle_trade_alert("Reversal at 6050 P1", None, "fake_pool", None)
        send_push.assert_called_once()
        assert "bypass_quiet_downgrade" not in send_push.call_args.kwargs

    @pytest.mark.asyncio
    async def test_p2_outranks_p1_bang(self, harness):
        send_push, announce, _, _ = harness
        await handle_trade_alert("P1! P2 reversal at 6050", None, "fake_pool", None)
        announce.assert_called_once_with("reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P2 TV Alert", message="reversal at 6050", channel="alerts", priority=2
        )

    @pytest.mark.asyncio
    async def test_p1_bang_outranks_plain_p1(self, harness):
        send_push, announce, _, _ = harness
        await handle_trade_alert("P1 P1! reversal at 6050", None, "fake_pool", None)
        announce.assert_called_once_with("reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="P1! TV Alert",
            message="reversal at 6050",
            channel="alerts",
            priority=1,
            bypass_quiet_downgrade=True,
        )


class TestWordBoundary:
    """Tokens match on word boundaries only. Toggle OFF isolates the non-match
    (so a false-positive would show up as an unexpected token push)."""

    @pytest.mark.parametrize("msg", ["Target P10 hit", "Target TIP1 hit", "Target P20 hit"])
    @pytest.mark.asyncio
    async def test_non_token_substrings_do_not_push_when_off(self, harness, msg):
        send_push, announce, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert(msg, None, "fake_pool", None)
        send_push.assert_not_called()
        announce.assert_called_once_with(msg, icons="📌")


class TestNoTokenUsesUISettings:
    """With no token, the manual toggle + priority dropdown govern the push."""

    @pytest.mark.asyncio
    async def test_no_token_pushes_at_default_when_on(self, harness):
        send_push, announce, _, _ = harness
        await handle_trade_alert("Reversal at 6050", None, "fake_pool", None)
        announce.assert_called_once_with("Reversal at 6050", icons="📌")
        send_push.assert_called_once_with(
            title="TV Alert",
            message="Reversal at 6050",
            channel="alerts",
            priority=1,
            bypass_quiet_downgrade=False,
        )

    @pytest.mark.asyncio
    async def test_no_token_no_push_when_off(self, harness):
        send_push, announce, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("Reversal at 6050", None, "fake_pool", None)
        send_push.assert_not_called()
        announce.assert_called_once_with("Reversal at 6050", icons="📌")

    @pytest.mark.asyncio
    async def test_no_token_uses_configured_priority(self, harness):
        send_push, _, _, push_target = harness
        push_target.return_value = ("alerts", 2, False)  # "critical"
        await handle_trade_alert("Reversal at 6050", None, "fake_pool", None)
        assert send_push.call_args.kwargs["priority"] == 2

    @pytest.mark.asyncio
    async def test_no_token_all_hours_bypasses(self, harness):
        send_push, _, _, push_target = harness
        push_target.return_value = ("alerts", 1, True)  # "all_hours"
        await handle_trade_alert("Reversal at 6050", None, "fake_pool", None)
        assert send_push.call_args.kwargs["bypass_quiet_downgrade"] is True

    @pytest.mark.asyncio
    async def test_pending_prefix_titles_the_push(self, harness):
        send_push, _, _, _ = harness
        await handle_trade_alert("Pending breakout setup", None, "fake_pool", None)
        send_push.assert_called_once()
        assert send_push.call_args.kwargs["title"] == "Pending Alert"

    @pytest.mark.asyncio
    async def test_reversal_pending_stays_tts_only(self, harness):
        send_push, announce, _, _ = harness
        await handle_trade_alert("Pending FVGREV reversal at 6050", None, "fake_pool", None)
        send_push.assert_not_called()
        announce.assert_called_once_with("Pending FVGREV reversal at 6050", icons="📌")

    @pytest.mark.asyncio
    async def test_reversal_pending_with_token_pushes(self, harness):
        send_push, _, _, _ = harness
        await handle_trade_alert("Pending FVGREV reversal at 6050 P2", None, "fake_pool", None)
        send_push.assert_called_once()
        assert send_push.call_args.kwargs["title"] == "P2 TV Alert"


class TestOffInstrumentAutoP1:
    """A manual alert on any symbol Keryx doesn't trade (not MES/MNQ/SPX) auto-
    escalates to a P1 push, so off-instrument alerts need no hand-typed 'P1' tag.
    The sender is read from the leading ticker token TradingView prepends."""

    @pytest.mark.asyncio
    async def test_off_instrument_pushes_p1_when_toggle_off(self, harness):
        send_push, announce, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("NVDA broke 500", None, "fake_pool", None)
        announce.assert_called_once_with("NVDA broke 500", icons="📌")
        send_push.assert_called_once_with(
            title="P1 TV Alert", message="NVDA broke 500", channel="alerts", priority=1
        )

    @pytest.mark.parametrize("ticker", ["MES1!", "MNQ1!", "SPX"])
    @pytest.mark.asyncio
    async def test_primary_ticker_not_auto_escalated(self, harness, ticker):
        send_push, _, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert(f"{ticker} tagged VWAP", None, "fake_pool", None)
        send_push.assert_not_called()

    @pytest.mark.asyncio
    async def test_explicit_p2_outranks_off_instrument_default(self, harness):
        send_push, _, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("NVDA broke 500 P2", None, "fake_pool", None)
        assert send_push.call_args.kwargs["title"] == "P2 TV Alert"
        assert send_push.call_args.kwargs["priority"] == 2

    @pytest.mark.asyncio
    async def test_off_instrument_p1_does_not_bypass_quiet(self, harness):
        send_push, _, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("NVDA broke 500", None, "fake_pool", None)
        assert "bypass_quiet_downgrade" not in send_push.call_args.kwargs

    @pytest.mark.asyncio
    async def test_no_leading_ticker_not_escalated(self, harness):
        send_push, _, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("broke above the level", None, "fake_pool", None)
        send_push.assert_not_called()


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
        send_push, announce, _, push_target = harness
        push_target.return_value = _TOGGLE_OFF
        await handle_trade_alert("MNQ approaching daily VWAP", None, "fake_pool", None)
        # source stays None → manual-alert branch → TTS. (Toggle off → no push.)
        announce.assert_called_once_with("MNQ approaching daily VWAP", icons="📌")
        send_push.assert_not_called()
