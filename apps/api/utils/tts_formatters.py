"""
TTS Formatting Utilities

Formats trade information for text-to-speech announcements.
This module is a pure formatter - no database access.
"""

from domain.types import TradeRow


def format_trade_open_for_tts(trade: TradeRow) -> str:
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


def format_scale_out_for_tts(
    ticker: str,
    direction: str,
    quantity: int,
    remaining_quantity: int,
    exit_reason: str,
    pnl_points: float,
    pnl_dollars: float,
) -> str:
    """
    Format scale-out (partial exit) for TTS announcement.

    Returns:
        TTS-friendly string like "Scaled out 2 contracts MES1 long at target 1.
        7 points. 70 dollar profit. 3 remaining."
    """
    pnl_word = "profit" if pnl_dollars >= 0 else "loss"

    # Make exit reason TTS-friendly: "target_1" -> "target 1"
    reason_text = exit_reason.replace("_", " ")

    return (
        f"Scaled out {quantity} contracts {ticker} {direction} at {reason_text}. "
        f"{abs(pnl_points):.1f} points. "
        f"{abs(pnl_dollars):.0f} dollar {pnl_word}. "
        f"{remaining_quantity} remaining."
    )


def format_trade_close_for_tts(trade: TradeRow) -> str:
    """
    Format trade close for TTS announcement.

    Args:
        trade: Trade dict with keys: ticker, direction, exit_reason,
               pnl_pct, pnl_dollars, entry_price, exit_price

    Returns:
        TTS-friendly string
    """
    pnl_dollars = trade.get("pnl_dollars")
    pnl_amount = float(pnl_dollars) if pnl_dollars is not None else 0.0
    pnl_word = "profit" if pnl_amount >= 0 else "loss"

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
    # exit_reason is injected into the trade dict by trade_service.close_trade()
    # (not part of TradeRow TypedDict since column was dropped)
    exit_reason = str(trade.get("exit_reason") or "closed")
    reason_text = reason_map.get(exit_reason, exit_reason)

    # Handle EMA exit reasons with direction-aware messaging
    # "lost_ema" is the exit reason code, but the message should reflect
    # what actually happened: longs lose EMA when price drops below,
    # shorts lose when price rises above
    if exit_reason == "lost_ema" or exit_reason.startswith("lost_"):
        if "ema" in exit_reason.lower():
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
        f"{abs(pnl_amount):.0f} dollar {pnl_word}."
    )
