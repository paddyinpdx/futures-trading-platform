"""
Unit tests for TTS formatting utilities.

Tests cover:
- format_trade_alert_for_tts: Trade alert announcement formatting
- format_qualification_result_for_tts: Qualification result formatting
- format_pending_trade_for_tts: Pending trade formatting
- format_scale_out_for_tts: Partial exit announcement formatting
"""

from utils.tts_formatters import (
    format_pending_trade_for_tts,
    format_qualification_result_for_tts,
    format_scale_out_for_tts,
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

    def test_mac(self):
        msg = format_trade_alert_for_tts("MAC", "MES", "bullish", 6911.0, "MAC|MES|bullish|6911")
        assert msg == "MES bullish moving average cross at 6911"

    def test_orb(self):
        msg = format_trade_alert_for_tts("ORB", "MES", "bullish", 6060.0, "ORB|MES|bullish|6060")
        assert msg == "MES bullish opening range breakout at 6060"

    def test_fvgrev(self):
        msg = format_trade_alert_for_tts(
            "FVGREV", "MES", "bullish", 6911.0, "FVGREV|MES|bullish|6911"
        )
        assert msg == "MES bullish FVG reversal at 6911"

    def test_fvgmo(self):
        msg = format_trade_alert_for_tts(
            "FVGMO", "MES", "bullish", 6050.0, "FVGMO|MES|bullish|6050"
        )
        assert msg == "MES bullish FVG momentum at 6050"

    def test_hls_bullish(self):
        msg = format_trade_alert_for_tts(
            "HLS", "MES", "bullish", 6950.25, "HLS|MES|bullish|Prior RTH High touch at 6950.25"
        )
        assert msg == "MES bullish prior rth high scalp at 6950"

    def test_hls_bearish(self):
        msg = format_trade_alert_for_tts(
            "HLS", "MES", "bearish", 6040.0, "HLS|MES|bearish|Prior RTH Low touch at 6040.00"
        )
        assert msg == "MES bearish prior rth low scalp at 6040"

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

    def test_gate_rejection_says_blocked(self):
        """Gate rejection (opposing_zone_wall) → 'blocked' matches red UI badge."""
        msg = format_qualification_result_for_tts(
            "REV", "bullish", "opposing_zone_wall", qualified=False
        )
        assert msg == "REV bullish trade alert blocked. Opposing zone wall."

    def test_conviction_fading_gate_says_blocked(self):
        """Gate rejection (conviction_fading) → 'blocked'."""
        msg = format_qualification_result_for_tts(
            "REV", "bearish", "conviction_fading", qualified=False
        )
        assert msg == "REV bearish trade alert blocked. Conviction not fading."

    def test_disqualified_unknown_reason_says_ignored(self):
        """Unknown reasons default to 'ignored' (not a known gate)."""
        msg = format_qualification_result_for_tts(
            "REV", "bullish", "some_new_gate", qualified=False
        )
        assert msg == "REV bullish trade alert ignored. Some new gate."


class TestFormatPendingTradeForTts:
    """Tests for pending trade TTS formatting."""

    def test_basic(self):
        msg = format_pending_trade_for_tts("MES", "bullish", 6935.25)
        assert msg == "Pending MES bullish order at 6935"

    def test_short(self):
        msg = format_pending_trade_for_tts("MNQ", "bearish", 21500.50)
        assert msg == "Pending MNQ bearish order at 21500"


class TestFormatScaleOutForTts:
    """Tests for scale-out TTS message formatting."""

    def test_profitable_scale_out(self):
        """Profitable scale-out should say 'profit' with correct values."""
        msg = format_scale_out_for_tts(
            ticker="MES",
            direction="long",
            quantity=2,
            remaining_quantity=3,
            exit_reason="remainder_tp",
            pnl_points=7.0,
            pnl_dollars=70.0,
        )
        assert "Scaled out 2 contracts MES long at remainder tp" in msg
        assert "7.0 points" in msg
        assert "70 dollar profit" in msg
        assert "3 remaining" in msg

    def test_losing_scale_out(self):
        """Negative P&L should say 'loss' with absolute values."""
        msg = format_scale_out_for_tts(
            ticker="MES",
            direction="short",
            quantity=1,
            remaining_quantity=2,
            exit_reason="tighter_stop",
            pnl_points=-3.5,
            pnl_dollars=-17.50,
        )
        assert "tighter stop" in msg
        assert "short" in msg
        assert "3.5 points" in msg
        assert "18 dollar loss" in msg  # abs(-17.50) rounded to 18
        assert "2 remaining" in msg

    def test_exit_reason_underscores_replaced(self):
        """Underscores in exit_reason should become spaces for TTS."""
        msg = format_scale_out_for_tts(
            ticker="MNQ",
            direction="long",
            quantity=1,
            remaining_quantity=1,
            exit_reason="remainder_tp",
            pnl_points=20.0,
            pnl_dollars=40.0,
        )
        assert "remainder tp" in msg
        assert "remainder_tp" not in msg

    def test_zero_pnl_is_profit(self):
        """Zero P&L should use 'profit' (not loss)."""
        msg = format_scale_out_for_tts(
            ticker="MES",
            direction="long",
            quantity=1,
            remaining_quantity=0,
            exit_reason="remainder_tp",
            pnl_points=0.0,
            pnl_dollars=0.0,
        )
        assert "profit" in msg
        assert "0 remaining" in msg
