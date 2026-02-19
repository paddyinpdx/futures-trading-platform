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
            "REV", "MES1", "bullish", 6935.25, "REV|MES1|bullish|Pin Bar|78|6935.25"
        )
        assert msg == "MES1 bullish reversal at 6935"

    def test_rev_bearish(self):
        msg = format_trade_alert_for_tts(
            "REV", "MES1", "bearish", 6935.75, "REV|MES1|bearish|Engulfing|82|6935.75"
        )
        assert msg == "MES1 bearish reversal at 6935"

    def test_revm(self):
        msg = format_trade_alert_for_tts("REVM", "MES1", "bullish", 6950.0, "REVM|MES1|bullish")
        assert msg == "MES1 bullish manual reversal at 6950"

    def test_mac(self):
        msg = format_trade_alert_for_tts("MAC", "MES1", "bullish", 6911.0, "MAC|MES1|bullish|6911")
        assert msg == "MES1 bullish moving average cross at 6911"

    def test_orb(self):
        msg = format_trade_alert_for_tts("ORB", "MES1", "bullish", 6060.0, "ORB|MES1|bullish|6060")
        assert msg == "MES1 bullish opening range breakout at 6060"

    def test_fvgrev(self):
        msg = format_trade_alert_for_tts(
            "FVGREV", "MES1", "bullish", 6911.0, "FVGREV|MES1|bullish|6911"
        )
        assert msg == "MES1 bullish FVG reversal at 6911"

    def test_fvgmo(self):
        msg = format_trade_alert_for_tts(
            "FVGMO", "MES1", "bullish", 6050.0, "FVGMO|MES1|bullish|6050"
        )
        assert msg == "MES1 bullish FVG momentum at 6050"

    def test_hls_bullish(self):
        msg = format_trade_alert_for_tts(
            "HLS", "MES1", "bullish", 6950.25, "HLS|MES1|bullish|PrevHigh|6950.25"
        )
        assert msg == "MES1 bullish previous RTH High scalp at 6950"

    def test_hls_bearish(self):
        msg = format_trade_alert_for_tts(
            "HLS", "MES1", "bearish", 6040.0, "HLS|MES1|bearish|PrevLow|6040"
        )
        assert msg == "MES1 bearish previous RTH Low scalp at 6040"

    def test_no_direction(self):
        msg = format_trade_alert_for_tts("REV", "MES1", None, 6935.0, "REV|MES1||Pin Bar|78|6935")
        assert msg == "MES1 reversal at 6935"

    def test_no_price(self):
        msg = format_trade_alert_for_tts("REV", "MES1", "bullish", None, "REV|MES1|bullish")
        assert msg == "MES1 bullish reversal"

    def test_unknown_source(self):
        msg = format_trade_alert_for_tts(
            "NEWTYPE", "MES1", "bullish", 7000.0, "NEWTYPE|MES1|bullish|7000"
        )
        assert msg == "MES1 bullish NEWTYPE at 7000"


class TestFormatQualificationResultForTts:
    """Tests for qualification result TTS formatting."""

    def test_qualified(self):
        msg = format_qualification_result_for_tts("REV", "bullish", "", qualified=True)
        assert msg == "REV bullish trade alert qualified."

    def test_disqualified_ranging_market(self):
        msg = format_qualification_result_for_tts(
            "REV", "bearish", "ranging_market", qualified=False
        )
        assert msg == "REV bearish trade alert blocked. Ranging market."

    def test_disqualified_outside_window_with_details(self):
        msg = format_qualification_result_for_tts(
            "REV", "bearish", "outside_allowed_window:09:15", qualified=False
        )
        assert msg == "REV bearish trade alert blocked. Outside its allowed trading window."

    def test_disqualified_freight_train(self):
        msg = format_qualification_result_for_tts(
            "MAC", "bullish", "freight_train", qualified=False
        )
        assert msg == "MAC bullish trade alert blocked. Freight train momentum against it."

    def test_disqualified_no_direction(self):
        msg = format_qualification_result_for_tts("REV", None, "max_trades", qualified=False)
        assert msg == "REV trade alert blocked. Maximum open trades reached."

    def test_disqualified_unknown_reason(self):
        msg = format_qualification_result_for_tts(
            "REV", "bullish", "some_new_gate", qualified=False
        )
        assert msg == "REV bullish trade alert blocked. Some new gate."


class TestFormatPendingTradeForTts:
    """Tests for pending trade TTS formatting."""

    def test_basic(self):
        msg = format_pending_trade_for_tts("MES1", "bullish", 6935.25)
        assert msg == "Pending MES1 bullish order at 6935"

    def test_short(self):
        msg = format_pending_trade_for_tts("MNQ1", "bearish", 21500.50)
        assert msg == "Pending MNQ1 bearish order at 21500"


class TestFormatScaleOutForTts:
    """Tests for scale-out TTS message formatting."""

    def test_profitable_scale_out(self):
        """Profitable scale-out should say 'profit' with correct values."""
        msg = format_scale_out_for_tts(
            ticker="MES1",
            direction="long",
            quantity=2,
            remaining_quantity=3,
            exit_reason="remainder_tp",
            pnl_points=7.0,
            pnl_dollars=70.0,
        )
        assert "Scaled out 2 contracts MES1 long at remainder tp" in msg
        assert "7.0 points" in msg
        assert "70 dollar profit" in msg
        assert "3 remaining" in msg

    def test_losing_scale_out(self):
        """Negative P&L should say 'loss' with absolute values."""
        msg = format_scale_out_for_tts(
            ticker="MES1",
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
            ticker="MNQ1",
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
            ticker="MES1",
            direction="long",
            quantity=1,
            remaining_quantity=0,
            exit_reason="remainder_tp",
            pnl_points=0.0,
            pnl_dollars=0.0,
        )
        assert "profit" in msg
        assert "0 remaining" in msg
