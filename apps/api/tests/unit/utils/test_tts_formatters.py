"""
Unit tests for TTS formatting utilities.

Tests cover:
- format_scale_out_for_tts: Partial exit announcement formatting
"""

from utils.tts_formatters import format_scale_out_for_tts


class TestFormatScaleOutForTts:
    """Tests for scale-out TTS message formatting."""

    def test_profitable_scale_out(self):
        """Profitable scale-out should say 'profit' with correct values."""
        msg = format_scale_out_for_tts(
            ticker="MES1",
            direction="long",
            quantity=2,
            remaining_quantity=3,
            exit_reason="target_1",
            pnl_points=7.0,
            pnl_dollars=70.0,
        )
        assert "Scaled out 2 contracts MES1 long at target 1" in msg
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
            exit_reason="runner_be_exit",
            pnl_points=-3.5,
            pnl_dollars=-17.50,
        )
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
            exit_reason="target_2",
            pnl_points=20.0,
            pnl_dollars=40.0,
        )
        assert "target 2" in msg
        assert "target_2" not in msg

    def test_zero_pnl_is_profit(self):
        """Zero P&L should use 'profit' (not loss)."""
        msg = format_scale_out_for_tts(
            ticker="MES1",
            direction="long",
            quantity=1,
            remaining_quantity=0,
            exit_reason="target_1",
            pnl_points=0.0,
            pnl_dollars=0.0,
        )
        assert "profit" in msg
        assert "0 remaining" in msg
