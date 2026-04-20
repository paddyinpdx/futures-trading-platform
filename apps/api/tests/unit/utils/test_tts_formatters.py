"""
Unit tests for TTS formatting utilities.

Tests cover:
- format_trade_alert_for_tts: Trade alert announcement formatting
- format_qualification_result_for_tts: Qualification result formatting
- format_pending_trade_for_tts: Pending trade formatting
- format_partial_close_for_tts: Partial exit announcement formatting
"""

from utils.tts_formatters import (
    format_pending_trade_for_tts,
    format_qualification_result_for_tts,
    format_partial_close_for_tts,
    format_trade_alert_for_tts,
)


class TestFormatTradeAlertForTts:
    """Tests for trade alert TTS formatting."""

    def test_rev_bullish(self):
        msg = format_trade_alert_for_tts(
            "REV", "MES", "bullish", 6935.25, "REV|MES|bullish|Pin Bar|78|6935.25"
        )
        assert msg == "MES bullish reversal at 6935"

    def test_rev_bearish(self):
        msg = format_trade_alert_for_tts(
            "REV", "MES", "bearish", 6935.75, "REV|MES|bearish|Engulfing|82|6935.75"
        )
        assert msg == "MES bearish reversal at 6935"

    def test_revm(self):
        msg = format_trade_alert_for_tts("REVM", "MES", "bullish", 6950.0, "REVM|MES|bullish")
        assert msg == "MES bullish manual reversal at 6950"

    def test_fvgrev(self):
        msg = format_trade_alert_for_tts(
            "FVGREV", "MES", "bullish", 6911.0, "FVGREV|MES|bullish|6911"
        )
        assert msg == "MES bullish FVG reversal at 6911"

    def test_no_direction(self):
        msg = format_trade_alert_for_tts("REV", "MES", None, 6935.0, "REV|MES||Pin Bar|78|6935")
        assert msg == "MES reversal at 6935"

    def test_no_price(self):
        msg = format_trade_alert_for_tts("REV", "MES", "bullish", None, "REV|MES|bullish")
        assert msg == "MES bullish reversal"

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

    def test_vrev_tts_only_phrasing(self):
        """VREV uses bespoke TTS-only phrasing — no direction, terminating period."""
        msg = format_trade_alert_for_tts(
            "VREV", "MNQ", "bullish", 25515.25, "VREV|222|MNQ1!|bullish|..."
        )
        assert msg == "Potential V-reversal at MNQ 25515."

    def test_rclm_tts_only_phrasing(self):
        """RCLM uses bespoke TTS-only phrasing — no direction, terminating period."""
        msg = format_trade_alert_for_tts(
            "RCLM", "MES", "bearish", 6050.75, "RCLM|333|MES1!|bearish|..."
        )
        assert msg == "Potential reclaim at MES 6050."

    def test_vrev_no_price_omits_price(self):
        msg = format_trade_alert_for_tts("VREV", "MNQ", "bullish", None, "VREV|...")
        assert msg == "Potential V-reversal at MNQ."

    def test_pin_tts_only_phrasing(self):
        """PIN uses bespoke TTS-only phrasing — no direction, terminating period."""
        msg = format_trade_alert_for_tts(
            "PIN", "MNQ", "bullish", 25100.25, "PIN|111|MNQ1!|bullish|..."
        )
        assert msg == "Potential pinbar at MNQ 25100."


class TestFormatQualificationResultForTts:
    """Tests for qualification result TTS formatting."""

    def test_qualified(self):
        msg = format_qualification_result_for_tts("REV", "bullish", "", qualified=True)
        assert msg == "REV bullish trade alert qualified."

    def test_disqualified_outside_window_says_ignored(self):
        """Early rejection (no qualification gate) → 'ignored' matches gray UI badge."""
        msg = format_qualification_result_for_tts(
            "REV", "bearish", "outside_allowed_window:09:15", qualified=False
        )
        assert msg == "REV bearish trade alert ignored. Outside its allowed trading window."

    def test_disqualified_no_direction_says_ignored(self):
        """max_trades is an early rejection → 'ignored'."""
        msg = format_qualification_result_for_tts("REV", None, "max_trades", qualified=False)
        assert msg == "REV trade alert ignored. Maximum open trades reached."

    def test_opposing_conviction_bulls_still_strong_blocked(self):
        """Gate rejection (opposing_conviction:bulls_still_strong) → 'blocked'."""
        msg = format_qualification_result_for_tts(
            "REV", "bearish", "opposing_conviction:bulls_still_strong", qualified=False
        )
        assert msg == "REV bearish trade alert blocked. Bulls still strong."

    def test_opposing_conviction_bears_still_strong_blocked(self):
        """Gate rejection (opposing_conviction:bears_still_strong) → 'blocked'."""
        msg = format_qualification_result_for_tts(
            "REV", "bullish", "opposing_conviction:bears_still_strong", qualified=False
        )
        assert msg == "REV bullish trade alert blocked. Bears still strong."

    def test_opposing_conviction_generic_fallback_blocked(self):
        """Generic opposing_conviction reason (no colon suffix) → 'blocked'."""
        msg = format_qualification_result_for_tts(
            "REV", "bearish", "opposing_conviction", qualified=False
        )
        assert msg == "REV bearish trade alert blocked. Opposing conviction not weakening."

    def test_disqualified_unknown_reason_says_ignored(self):
        """Unknown reasons default to 'ignored' (not a known gate)."""
        msg = format_qualification_result_for_tts(
            "REV", "bullish", "some_new_gate", qualified=False
        )
        # Underscores left as-is; normalize_for_speech() handles them globally
        assert msg == "REV bullish trade alert ignored. Some_new_gate."


class TestFormatPendingTradeForTts:
    """Tests for pending trade TTS formatting."""

    def test_basic(self):
        msg = format_pending_trade_for_tts("MES", "bullish", 6935.25)
        assert msg == "Pending MES bullish order at 6935"

    def test_short(self):
        msg = format_pending_trade_for_tts("MNQ", "bearish", 21500.50)
        assert msg == "Pending MNQ bearish order at 21500"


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
            exit_reason="tighter_stop",
            pnl_points=-3.5,
            pnl_dollars=-17.50,
        )
        # Underscores left as-is; normalize_for_speech() handles them globally
        assert "tighter_stop" in msg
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
