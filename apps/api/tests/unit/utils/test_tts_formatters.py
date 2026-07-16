"""
Unit tests for TTS formatting utilities.

Tests cover:
- format_trade_alert_for_tts: Trade alert announcement formatting
- format_qualification_result_for_tts: Qualification result formatting
- format_pending_trade_for_tts: Pending trade formatting
- format_partial_close_for_tts: Partial exit announcement formatting
"""

from datetime import datetime, timezone

import pytest

from utils.tts_formatters import (
    aligned_candle_close_timeframes,
    format_candle_close_narrative_for_tts,
    format_directional_bias_block_for_push,
    format_directional_bias_block_for_tts,
    format_pending_approval_trade_for_tts,
    format_pending_trade_for_tts,
    format_qualification_result_for_tts,
    format_partial_close_for_tts,
    format_trade_alert_for_tts,
    format_trade_open_for_tts,
)


class TestFormatTradeAlertForTts:
    """Tests for trade alert TTS formatting."""

    def test_fvgrev_bullish(self):
        msg = format_trade_alert_for_tts(
            "FVGREV", "MES", "bullish", 6911.0, "FVGREV|MES|bullish|6911"
        )
        assert msg == "MES bullish FVG reversal at 6911"

    def test_no_direction(self):
        msg = format_trade_alert_for_tts("FVGREV", "MES", None, 6911.0, "FVGREV|MES||6911")
        assert msg == "MES FVG reversal at 6911"

    def test_no_price(self):
        msg = format_trade_alert_for_tts("FVGREV", "MES", "bullish", None, "FVGREV|MES|bullish")
        assert msg == "MES bullish FVG reversal"

    def test_unknown_source(self):
        msg = format_trade_alert_for_tts(
            "NEWTYPE", "MES", "bullish", 7000.0, "NEWTYPE|MES|bullish|7000"
        )
        assert msg == "MES bullish NEWTYPE at 7000"

    def test_bbrev_spx_bullish(self):
        msg = format_trade_alert_for_tts(
            "BBREV_SPX", "SPX", "bullish", 6500.0, "BBREV_SPX|SPX|bullish|6500"
        )
        assert msg == "SPX bullish SPX options signal at 6500"

    def test_bbrev_spx_bearish(self):
        msg = format_trade_alert_for_tts(
            "BBREV_SPX", "SPX", "bearish", 6480.0, "BBREV_SPX|SPX|bearish|6480"
        )
        assert msg == "SPX bearish SPX options signal at 6480"

    def test_nwc_speaks_payload_label_with_direction(self):
        """NWC reads the LABEL field (index 5): {ticker} {Direction phrase} at {price}."""
        msg = format_trade_alert_for_tts(
            "NWC",
            "MNQ",
            "bullish",
            25200.5,
            "NWC|444|MNQ1!|engulf|bullish|engulfing|25190|25210|25180|25200.5",
        )
        assert msg == "MNQ Bullish engulfing at 25200."

    def test_nwc_multiword_label(self):
        """A multi-word LABEL (power move) is spoken verbatim."""
        msg = format_trade_alert_for_tts(
            "NWC",
            "MNQ",
            "bearish",
            25405.0,
            "NWC|234|MNQ1!|pwr|bearish|power move|25450|25452|25400|25405",
        )
        assert msg == "MNQ Bearish power move at 25405."

    def test_nwc_no_direction(self):
        """An empty DIR token → no direction prefix; label still capitalized."""
        msg = format_trade_alert_for_tts(
            "NWC", "MNQ", None, 25200.5, "NWC|444|MNQ1!|engulf||engulfing|25190|25210|25180|25200.5"
        )
        assert msg == "MNQ Engulfing at 25200."

    def test_nwc_no_price_omits_price(self):
        msg = format_trade_alert_for_tts(
            "NWC", "MNQ", "bullish", None, "NWC|444|MNQ1!|pin|bullish|large wick|x|x|x|x"
        )
        assert msg == "MNQ Bullish large wick."


class TestFormatQualificationResultForTts:
    """Tests for qualification result TTS formatting."""

    def test_qualified(self):
        msg = format_qualification_result_for_tts("FVGREV", "bullish", "", qualified=True)
        assert msg == "FVG reversal bullish trade alert qualified."

    def test_disqualified_outside_window_says_ignored(self):
        """Early rejection (no qualification gate) → 'ignored' matches gray UI badge."""
        msg = format_qualification_result_for_tts(
            "FVGREV", "bearish", "outside_allowed_window:09:15", qualified=False
        )
        assert msg == (
            "FVG reversal bearish trade alert ignored. Outside its allowed trading window."
        )

    def test_disqualified_no_direction_says_ignored(self):
        """max_trades is an early rejection → 'ignored'."""
        msg = format_qualification_result_for_tts("FVGREV", None, "max_trades", qualified=False)
        assert msg == "FVG reversal trade alert ignored. Maximum open trades reached."

    def test_disqualified_unknown_reason_says_ignored(self):
        """Unknown reasons default to 'ignored' (not a known gate)."""
        msg = format_qualification_result_for_tts(
            "FVGREV", "bullish", "some_new_gate", qualified=False
        )
        # Underscores left as-is; normalize_for_speech() handles them globally
        assert msg == "FVG reversal bullish trade alert ignored. Some_new_gate."

    def test_pre_on_skip_speaks_pre_overnight_session(self):
        """extended_hours_pre_on_skipped must not reach TTS as the raw code
        (Polly mangles "pre on" → "pree-on"). Spoken as Pre-Overnight Session."""
        msg = format_qualification_result_for_tts(
            "FVGREV", "bearish", "extended_hours_pre_on_skipped", qualified=False
        )
        assert msg == "FVG reversal bearish trade alert ignored. Pre-overnight session."


class TestFormatPendingTradeForTts:
    """Tests for pending trade TTS formatting.

    Direction is always normalized to "long"/"short" for speech — the operator
    hears trade-direction vocabulary, never the indicator's bullish/bearish.
    """

    def test_basic_normalizes_bullish_to_long(self):
        msg = format_pending_trade_for_tts("MES", "bullish", 6935.25)
        assert msg == "Pending MES long order at 6935"

    def test_normalizes_bearish_to_short(self):
        msg = format_pending_trade_for_tts("MNQ", "bearish", 21500.50)
        assert msg == "Pending MNQ short order at 21500"

    def test_passes_long_through_unchanged(self):
        msg = format_pending_trade_for_tts("MES", "long", 6935.0)
        assert msg == "Pending MES long order at 6935"


class TestFormatTradeOpenForTts:
    """Tests for trade-open TTS formatting (the #3 message in the open flow)."""

    def test_open_normalizes_bullish_to_long(self):
        msg = format_trade_open_for_tts(
            {"ticker": "MNQ", "direction": "bullish", "entry_price": 21450},
            alert_source="FVGREV",
        )
        assert msg == "Opened MNQ long for FVG reversal at 21450."

    def test_open_normalizes_bearish_to_short(self):
        msg = format_trade_open_for_tts(
            {"ticker": "MES", "direction": "bearish", "entry_price": 6911},
            alert_source="FVGREV",
        )
        assert msg == "Opened MES short for FVG reversal at 6911."

    def test_open_passes_long_through_unchanged(self):
        msg = format_trade_open_for_tts(
            {"ticker": "MNQ", "direction": "long", "entry_price": 21450},
            alert_source="FVGREV",
        )
        assert msg == "Opened MNQ long for FVG reversal at 21450."

    def test_open_without_source_omits_source_phrase(self):
        msg = format_trade_open_for_tts(
            {"ticker": "MNQ", "direction": "long", "entry_price": 21450},
        )
        assert msg == "Opened MNQ long at 21450."

    def test_contract_ticker_overrides_ticker(self):
        # Continuous → contract-specific (e.g. MNQH26) for accurate operator speech.
        msg = format_trade_open_for_tts(
            {
                "ticker": "MNQ",
                "contract_ticker": "MNQH26",
                "direction": "short",
                "entry_price": 21500,
            },
            alert_source="FVGREV",
        )
        assert msg == "Opened MNQH26 short for FVG reversal at 21500."


class TestFormatPendingApprovalTradeForTts:
    """Tests for the AR-window TTS (#3 replacement for approval-required trades).

    Pins the user-facing contract:
      "Pending MNQ long for FVG reversal at 21450. Approval is required."
    """

    def test_pending_approval_basic_phrasing(self):
        msg = format_pending_approval_trade_for_tts(
            {
                "ticker": "MNQ",
                "direction": "long",
                "entry_price": 21450,
                "limit_price": 21450,
            },
            alert_source="FVGREV",
        )
        assert msg == "Pending MNQ long for FVG reversal at 21450. Approval is required."

    def test_normalizes_bullish_to_long(self):
        msg = format_pending_approval_trade_for_tts(
            {"ticker": "MNQ", "direction": "bullish", "entry_price": 21450},
            alert_source="FVGREV",
        )
        assert "MNQ long" in msg
        assert "bullish" not in msg
        assert msg.endswith(". Approval is required.")

    def test_normalizes_bearish_to_short(self):
        msg = format_pending_approval_trade_for_tts(
            {"ticker": "MNQ", "direction": "bearish", "entry_price": 21450},
            alert_source="FVGREV",
        )
        assert "MNQ short" in msg
        assert "bearish" not in msg

    def test_falls_back_to_entry_price_when_limit_missing(self):
        # pending_approval rows have no keryx_orders entry leg yet, so the
        # in-memory dict may carry only entry_price. The TTS must still speak
        # the proposed limit price (= entry_price for AR rows).
        msg = format_pending_approval_trade_for_tts(
            {
                "ticker": "MNQ",
                "direction": "long",
                "entry_price": 21450,
                # no limit_price key
            },
            alert_source="FVGREV",
        )
        assert "at 21450" in msg

    def test_explicit_limit_price_wins_over_entry_price(self):
        msg = format_pending_approval_trade_for_tts(
            {
                "ticker": "MNQ",
                "direction": "long",
                "entry_price": 21450,
                "limit_price": 21425,
            },
            alert_source="FVGREV",
        )
        assert "at 21425" in msg
        assert "21450" not in msg

    def test_unknown_source_uses_raw_code(self):
        msg = format_pending_approval_trade_for_tts(
            {"ticker": "MES", "direction": "long", "entry_price": 6000},
            alert_source="MYSTERY",
        )
        # Unknown source falls back to the raw code in the "for ..." clause.
        assert "for MYSTERY" in msg
        assert msg.endswith(". Approval is required.")

    def test_no_source_omits_source_phrase(self):
        msg = format_pending_approval_trade_for_tts(
            {"ticker": "MES", "direction": "long", "entry_price": 6000},
        )
        assert msg == "Pending MES long at 6000. Approval is required."

    def test_contract_ticker_overrides_ticker(self):
        msg = format_pending_approval_trade_for_tts(
            {
                "ticker": "MNQ",
                "contract_ticker": "MNQH26",
                "direction": "long",
                "entry_price": 21450,
            },
            alert_source="FVGREV",
        )
        assert "MNQH26 long" in msg


class TestApprovalReasonPhrasing:
    """The approval TTS names *why* approval is required (reasons can stack)."""

    def _trade(self):
        return {"ticker": "MNQ", "direction": "short", "entry_price": 21450, "limit_price": 21450}

    def test_no_reasons_falls_back_to_generic(self):
        msg = format_pending_approval_trade_for_tts(self._trade(), alert_source="FVGREV")
        assert msg.endswith(". Approval is required.")

    def test_window_reason_speaks_end_time_pacific(self):
        msg = format_pending_approval_trade_for_tts(
            self._trade(),
            alert_source="FVGREV",
            approval_reasons=["window"],
            approval_window_end="07:30",
        )
        assert msg.endswith("Approval required: the approval window until 7:30 Pacific.")

    def test_window_reason_without_end_omits_time(self):
        msg = format_pending_approval_trade_for_tts(
            self._trade(), alert_source="FVGREV", approval_reasons=["window"]
        )
        assert msg.endswith("Approval required: the approval window.")

    def test_bias_reason(self):
        msg = format_pending_approval_trade_for_tts(
            self._trade(), alert_source="FVGREV", approval_reasons=["bias"]
        )
        assert msg.endswith("Approval required: directional bias.")

    def test_gated_reason(self):
        msg = format_pending_approval_trade_for_tts(
            self._trade(), alert_source="FVGREV", approval_reasons=["gated"]
        )
        assert msg.endswith("Approval required: indicator gating.")

    def test_window_and_bias_stack(self):
        msg = format_pending_approval_trade_for_tts(
            self._trade(),
            alert_source="FVGREV",
            approval_reasons=["window", "bias"],
            approval_window_end="07:30",
        )
        assert msg.endswith(
            "Approval required: the approval window until 7:30 Pacific and directional bias."
        )

    def test_three_reasons_use_oxford_comma(self):
        msg = format_pending_approval_trade_for_tts(
            self._trade(),
            alert_source="FVGREV",
            approval_reasons=["window", "bias", "gated"],
            approval_window_end="07:30",
        )
        assert msg.endswith(
            "the approval window until 7:30 Pacific, directional bias, and indicator gating."
        )


class TestDirectionalBiasBlockFormatting:
    """Spoken + push heads-up when directional bias blocks a would-be trade."""

    def test_tts_basic(self):
        msg = format_directional_bias_block_for_tts("MNQ", "bearish", "FVGREV")
        assert msg == "Blocked MNQ short for FVG reversal. Directional bias is on."

    def test_tts_normalizes_direction(self):
        msg = format_directional_bias_block_for_tts("MNQ", "bullish", "FVGREV")
        assert "MNQ long" in msg
        assert "bullish" not in msg

    def test_tts_without_source(self):
        msg = format_directional_bias_block_for_tts("MES", "short", None)
        assert msg == "Blocked MES short. Directional bias is on."

    def test_push_body_mentions_would_have_opened_and_how_to_disable(self):
        body = format_directional_bias_block_for_push("MNQ", "bearish", "FVGREV")
        assert "MNQ short" in body
        assert "FVG reversal" in body
        assert "would have opened" in body
        assert "Turn off directional bias" in body


class TestFormatPartialCloseForTts:
    """Tests for partial close TTS message formatting."""

    def test_profitable_partial_close(self):
        """Profitable partial close should say 'profit' with correct values."""
        msg = format_partial_close_for_tts(
            ticker="MES",
            direction="long",
            quantity=2,
            remaining_quantity=3,
            exit_reason="tp:remainder",
            pnl_points=7.0,
            pnl_dollars=70.0,
        )
        assert "Closed 2 contracts MES long at tp:remainder" in msg
        assert "7.0 points" in msg
        assert "70 dollar profit" in msg
        assert "3 remaining" in msg

    def test_losing_partial_close(self):
        """Negative P&L should say 'loss' with absolute values."""
        msg = format_partial_close_for_tts(
            ticker="MES",
            direction="short",
            quantity=1,
            remaining_quantity=2,
            exit_reason="tighten_on_in_profit",
            pnl_points=-3.5,
            pnl_dollars=-17.50,
        )
        # Underscores left as-is; normalize_for_speech() handles them globally
        assert "tighten_on_in_profit" in msg
        assert "short" in msg
        assert "3.5 points" in msg
        assert "18 dollar loss" in msg  # abs(-17.50) rounded to 18
        assert "2 remaining" in msg

    def test_exit_reason_underscores_replaced(self):
        """Underscores in exit_reason should become spaces for TTS."""
        msg = format_partial_close_for_tts(
            ticker="MNQ",
            direction="long",
            quantity=1,
            remaining_quantity=1,
            exit_reason="tp:remainder",
            pnl_points=20.0,
            pnl_dollars=40.0,
        )
        assert "tp:remainder" in msg

    def test_zero_pnl_is_profit(self):
        """Zero P&L should use 'profit' (not loss)."""
        msg = format_partial_close_for_tts(
            ticker="MES",
            direction="long",
            quantity=1,
            remaining_quantity=0,
            exit_reason="tp:remainder",
            pnl_points=0.0,
            pnl_dollars=0.0,
        )
        assert "profit" in msg
        assert "0 remaining" in msg


class TestAlignedCandleCloseTimeframes:
    """Which timeframes close at a given UTC 5m boundary.

    Higher TFs are anchored to UTC midnight (matches TV defaults for futures):
      - 15m: minute % 15 == 0
      - 1H : minute == 0
      - 4H : minute == 0 AND hour % 4 == 0
    """

    def test_minute_05_only_5m(self):
        # 07:05 UTC — only 5m boundary fires.
        ts = datetime(2026, 5, 18, 7, 5, tzinfo=timezone.utc)
        assert aligned_candle_close_timeframes(ts) == ["5m"]

    def test_minute_15_adds_15m(self):
        # 07:15 UTC — 5m + 15m.
        ts = datetime(2026, 5, 18, 7, 15, tzinfo=timezone.utc)
        assert aligned_candle_close_timeframes(ts) == ["5m", "15m"]

    def test_minute_45_adds_15m(self):
        # 07:45 UTC — still 5m + 15m (1H is on the hour).
        ts = datetime(2026, 5, 18, 7, 45, tzinfo=timezone.utc)
        assert aligned_candle_close_timeframes(ts) == ["5m", "15m"]

    def test_minute_00_non_4h_hour_adds_15m_and_1h(self):
        # 07:00 UTC — hour % 4 != 0, so 4H does NOT fire. 5m + 15m + 1H.
        ts = datetime(2026, 5, 18, 7, 0, tzinfo=timezone.utc)
        assert aligned_candle_close_timeframes(ts) == ["5m", "15m", "1H"]

    def test_minute_00_4h_aligned_hour_adds_all(self):
        # 08:00 UTC — hour % 4 == 0, so all four fire. Matches the user's
        # 0800 example exactly.
        ts = datetime(2026, 5, 18, 8, 0, tzinfo=timezone.utc)
        assert aligned_candle_close_timeframes(ts) == ["5m", "15m", "1H", "4H"]

    def test_midnight_utc_includes_4h(self):
        # 00:00 UTC — hour 0, 0 % 4 == 0, so all four close.
        ts = datetime(2026, 5, 18, 0, 0, tzinfo=timezone.utc)
        assert aligned_candle_close_timeframes(ts) == ["5m", "15m", "1H", "4H"]


class TestFormatCandleCloseNarrativeForTts:
    """Pins the spoken phrasing across the four valid TF combinations.

    Singular ("candle is closing") only when exactly one TF; plural otherwise.
    Unit said once at end: "hour" if any hour-TF present, else "minute".
    Bare numbers — "1 hour" not "1H", "5" not "5m".
    """

    def test_5m_only_singular_minute(self):
        msg = format_candle_close_narrative_for_tts(["5m"])
        assert msg == (
            "5 minute candle is closing, update your narrative, using levels as checkpoints."
        )

    def test_5m_15m_plural_minute(self):
        # 07:45 / 07:30 — matches the user's example "5 and 15 minute…".
        msg = format_candle_close_narrative_for_tts(["5m", "15m"])
        assert msg == (
            "5 and 15 minute candles are closing, update your narrative, "
            "using levels as checkpoints."
        )

    def test_5m_15m_1h_plural_hour(self):
        # 07:00 — non-4H hour. User-provided phrasing pattern.
        msg = format_candle_close_narrative_for_tts(["5m", "15m", "1H"])
        assert msg == (
            "5, 15 and 1 hour candles are closing, update your narrative, "
            "using levels as checkpoints."
        )

    def test_5m_15m_1h_4h_plural_hour(self):
        # 08:00 — matches the user's example exactly:
        # "5, 15 and 1 hour candles are closing" extended for 4H.
        msg = format_candle_close_narrative_for_tts(["5m", "15m", "1H", "4H"])
        assert msg == (
            "5, 15, 1 and 4 hour candles are closing, update your narrative, "
            "using levels as checkpoints."
        )

    def test_empty_raises(self):
        import pytest

        with pytest.raises(ValueError, match="at least one timeframe"):
            format_candle_close_narrative_for_tts([])

    def test_message_always_ends_with_update_phrase(self):
        # Guardrail: the "update your narrative, using levels as checkpoints"
        # tail is the user-facing contract for this announcement.
        for tfs in (["5m"], ["5m", "15m"], ["5m", "15m", "1H"], ["5m", "15m", "1H", "4H"]):
            msg = format_candle_close_narrative_for_tts(tfs)
            assert msg.endswith("update your narrative, using levels as checkpoints.")


class TestSecondsToNext5mBoundary:
    """Pins the scheduler's wake-up math. Wrong boundary calc → missed candles
    or duplicate fires."""

    def test_exactly_on_boundary_sleeps_full_5min(self):
        from schedulers.candle_close import _seconds_to_next_5m_boundary

        # 07:00:00 → next boundary is 07:05:00 = 300s.
        # (Edge case: if we're exactly on a boundary we want to advance, not fire again.)
        ts = datetime(2026, 5, 18, 7, 0, 0, tzinfo=timezone.utc)
        assert _seconds_to_next_5m_boundary(ts) == 300

    def test_just_past_boundary_sleeps_almost_5min(self):
        from schedulers.candle_close import _seconds_to_next_5m_boundary

        ts = datetime(2026, 5, 18, 7, 0, 1, tzinfo=timezone.utc)
        assert _seconds_to_next_5m_boundary(ts) == pytest.approx(299, abs=1)

    def test_mid_interval_targets_next_5min(self):
        from schedulers.candle_close import _seconds_to_next_5m_boundary

        # 07:03:00 → next boundary 07:05:00 = 120s.
        ts = datetime(2026, 5, 18, 7, 3, 0, tzinfo=timezone.utc)
        assert _seconds_to_next_5m_boundary(ts) == 120

    def test_at_55_minutes_crosses_hour(self):
        from schedulers.candle_close import _seconds_to_next_5m_boundary

        # 07:56:00 → next boundary 08:00:00 = 240s. Must NOT compute as :60.
        ts = datetime(2026, 5, 18, 7, 56, 0, tzinfo=timezone.utc)
        assert _seconds_to_next_5m_boundary(ts) == 240

    def test_at_59_seconds_before_hour_crosses_correctly(self):
        from schedulers.candle_close import _seconds_to_next_5m_boundary

        # 07:59:30 → next boundary 08:00:00 = 30s.
        ts = datetime(2026, 5, 18, 7, 59, 30, tzinfo=timezone.utc)
        assert _seconds_to_next_5m_boundary(ts) == 30

    def test_minimum_sleep_is_one_second(self):
        from schedulers.candle_close import _seconds_to_next_5m_boundary

        # 07:04:59.5 → boundary at 07:05:00 ≈ 0.5s. Clamp to 1.
        ts = datetime(2026, 5, 18, 7, 4, 59, 500_000, tzinfo=timezone.utc)
        assert _seconds_to_next_5m_boundary(ts) >= 1.0
