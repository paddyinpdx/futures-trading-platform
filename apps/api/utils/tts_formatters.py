"""
TTS Formatting Utilities

Formats trade information for text-to-speech announcements.
This module is a pure formatter - no database access.
"""


def format_trade_open_for_tts(trade: dict) -> str:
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


def format_trade_close_for_tts(trade: dict) -> str:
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
        # EMA exit reasons (dynamically generated as lost_5m{period}ema)
        "lost_5m8ema": "lost the 5 minute 8 E M A",
        "lost_5m21ema": "lost the 5 minute 21 E M A",
        "lost_ema": "lost the E M A",
    }
    reason_text = reason_map.get(trade["exit_reason"], trade["exit_reason"])

    # Fallback for any EMA exit reason not in map (e.g., lost_5m13ema)
    if reason_text == trade["exit_reason"] and trade["exit_reason"].startswith("lost_"):
        if "ema" in trade["exit_reason"].lower():
            reason_text = "lost the 5 minute E M A"

    ticker = trade.get("ticker", "futures")
    direction = trade.get("direction", "")

    # For futures (MES, MNQ), show points instead of percentage
    # Percentage of underlying is misleading for leveraged instruments
    is_futures = ticker.upper().startswith(("MES", "MNQ"))

    if is_futures:
        # Calculate points moved
        entry_price = float(trade.get("entry_price", 0) or 0)
        exit_price = float(trade.get("exit_price", 0) or 0)
        points = abs(exit_price - entry_price)
        pnl_text = f"{points:.1f} points {pnl_word}"
    else:
        pnl_text = f"{abs(trade['pnl_pct']):.0f} percent {pnl_word}"

    return (
        f"Closed {ticker} {direction}. "
        f"{reason_text}. "
        f"{pnl_text}. "
        f"{abs(trade['pnl_dollars']):.0f} dollars."
    )
