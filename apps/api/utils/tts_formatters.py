"""
TTS Formatting Utilities

Formats trade information for text-to-speech announcements.
This module is a pure formatter - no database access.
"""

from typing import Any


def format_trade_open_for_tts(trade: dict[str, Any]) -> str:
    """
    Format trade open for TTS announcement.

    Args:
        trade: Trade dict with keys: ticker, direction, entry_price,
               and optionally qualified_score

    Returns:
        TTS-friendly string
    """
    # Use qualified_score from trade dict if available
    confidence_text = ""
    qualified_score = trade.get("qualified_score")
    if qualified_score is not None:
        confidence_text = f"Confidence {qualified_score}. "

    ticker = trade.get("ticker", "futures")
    direction = trade.get("direction", "")
    entry_price = trade.get("entry_price", 0)
    return f"Opened {ticker} {direction} at {entry_price:.2f}. {confidence_text}"


def format_trade_close_for_tts(trade: dict[str, Any]) -> str:
    """
    Format trade close for TTS announcement.

    Args:
        trade: Trade dict with keys: ticker, direction, exit_reason,
               pnl_pct, pnl_dollars, entry_price, exit_price

    Returns:
        TTS-friendly string
    """
    pnl_word = "profit" if trade["pnl_dollars"] >= 0 else "loss"

    reason_map = {
        "target": "target hit",
        "stop_loss": "stop loss",
        "breakeven": "break even stop",
        "trailing_stop": "trailing stop",
        "eod_close": "end of day",
        "settlement": "settlement",
        "direction_change": "direction change",
        "manual": "manually closed",
        "price_target": "price target hit",
        "price_stop": "price stop loss",
        "price_breakeven": "price break even stop",
    }
    reason_text = reason_map.get(trade["exit_reason"], trade["exit_reason"])

    # Handle EMA exit reasons with direction-aware messaging
    # "lost_ema" is the exit reason code, but the message should reflect
    # what actually happened: longs lose EMA when price drops below,
    # shorts lose when price rises above
    if trade["exit_reason"] == "lost_ema" or trade["exit_reason"].startswith("lost_"):
        if "ema" in trade["exit_reason"].lower():
            is_long = trade.get("direction") in ("long", "bullish")
            if is_long:
                reason_text = "price closed below the 5 minute 8 E M A"
            else:
                reason_text = "price closed above the 5 minute 8 E M A"

    ticker = trade.get("ticker", "futures")
    direction = trade.get("direction", "")

    # Always show points and dollars (percentage is misleading for leveraged instruments)
    entry_price = float(trade.get("entry_price", 0) or 0)
    exit_price = float(trade.get("exit_price", 0) or 0)
    points = abs(exit_price - entry_price)

    return (
        f"Closed {ticker} {direction}. "
        f"{reason_text}. "
        f"{points:.1f} points. "
        f"{abs(trade['pnl_dollars']):.0f} dollar {pnl_word}."
    )
