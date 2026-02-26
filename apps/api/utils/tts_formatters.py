"""
TTS Formatting Utilities

Formats trade information for text-to-speech announcements.
This module is a pure formatter - no database access.
"""

from domain.types import TradeRow
from utils.instruments import get_trade_pnl_dollars

# Source code → human-readable name for trade alert TTS
_SOURCE_NAMES: dict[str, str | None] = {
    "REV": "reversal",
    "REVM": "manual reversal",
    "MAC": "moving average cross",
    "ORB": "opening range breakout",
    "FVGREV": "FVG reversal",
    "FVGMO": "FVG momentum",
    "HLS": None,  # special handling: "previous RTH high scalp" / "previous RTH low scalp"
}

# Skip reason code → spoken phrase
_SKIP_REASON_SPEECH: dict[str, str] = {
    "outside_allowed_window": "outside its allowed trading window",
    "max_trades": "maximum open trades reached",
    "duplicate_rev_direction": "duplicate reversal in same direction",
    "rev_counter_fvgrev": "countered by opposing FVG reversal",
    "opposing_zone_wall": "opposing zone wall",
    "level_congestion": "level congestion ahead",
    "conviction_fading": "conviction not fading",
    "alert_type_disabled": "alert type disabled",
    "alert_ticker_mismatch": "ticker mismatch",
    "daily_loss_limit_reached": "daily loss limit reached",
}

# Gate rejections say "blocked" (red badge in UI); early rejections say "ignored" (gray badge).
# Matches frontend logic: qualificationDetails.action === 'skip' → Blocked, else → Ignored.
_GATE_REASONS: frozenset[str] = frozenset(
    {
        "opposing_zone_wall",
        "level_congestion",
        "conviction_fading",
    }
)


def format_trade_alert_for_tts(
    source: str,
    ticker: str,
    direction: str | None,
    price: float | None,
    message: str,
) -> str:
    """Format a trade alert for TTS. Converts structured fields to natural speech.

    Args:
        source: Alert source code (REV, MAC, etc.)
        ticker: Instrument ticker
        direction: bullish/bearish or None
        price: Alert price or None
        message: Raw pipe-delimited message (used for HLS level extraction)
    """
    # Build source name
    if source == "HLS":
        # Extract level from message: "HLS|MES|bearish|Prior RTH High touch at 6050.25"
        parts = message.split("|")
        touch_text = parts[3] if len(parts) > 3 else "level"
        # Strip " touch at PRICE" suffix to get the display name
        level_spoken = (
            touch_text.split(" touch at")[0].strip() if " touch at" in touch_text else touch_text
        )
        name = f"{level_spoken.lower()} scalp"
    else:
        # HLS handled above; remaining sources always have str values in _SOURCE_NAMES
        name = _SOURCE_NAMES.get(source) or source

    # Build the sentence
    dir_str = f" {direction}" if direction else ""
    price_str = f" at {int(price)}" if price is not None else ""
    return f"{ticker}{dir_str} {name}{price_str}"


def format_qualification_result_for_tts(
    source: str,
    direction: str | None,
    reason: str,
    qualified: bool,
) -> str:
    """Format qualification result for TTS announcement.

    Args:
        source: Alert source code (REV, MAC, etc.)
        direction: bullish/bearish or None
        reason: Skip reason code (e.g. "outside_allowed_window:09:15") or empty
        qualified: True if alert qualified, False if blocked
    """
    dir_str = f" {direction}" if direction else ""

    if qualified:
        return f"{source}{dir_str} trade alert qualified."

    # Extract base reason (strip any colon-separated details)
    base_reason = reason.split(":")[0] if reason else "unknown"
    spoken = _SKIP_REASON_SPEECH.get(base_reason, base_reason.replace("_", " "))
    verb = "blocked" if base_reason in _GATE_REASONS else "ignored"
    return f"{source}{dir_str} trade alert {verb}. {spoken.capitalize()}."


def format_pending_trade_for_tts(ticker: str, direction: str, limit_price: float) -> str:
    """Format pending (limit order) trade for TTS announcement."""
    return f"Pending {ticker} {direction} order at {int(limit_price)}"


def format_trade_open_for_tts(trade: TradeRow) -> str:
    """
    Format trade open for TTS announcement.

    Args:
        trade: Trade dict with keys: ticker, direction, entry_price

    Returns:
        TTS-friendly string
    """
    ticker = trade.get("ticker", "futures")
    direction = trade.get("direction", "")
    entry_price = trade.get("entry_price", 0)
    return f"Opened {ticker} {direction} at {entry_price:.2f}."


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
        TTS-friendly string like "Scaled out 2 contracts MES long at target 1.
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
               pnl_points, entry_price, exit_price

    Returns:
        TTS-friendly string
    """
    pnl_amount = get_trade_pnl_dollars(trade)
    pnl_word = "profit" if pnl_amount >= 0 else "loss"

    reason_map = {
        "target": "target hit",
        "stop_loss": "stop loss",
        "tighter_stop": "tighter stop",
        "remainder_tp": "remainder take profit",
        "eod_close": "end of day",
        "settlement": "settlement",
        "direction_change": "direction change",
        "manual": "manually closed",
        "price_target": "price target hit",
        "price_stop": "price stop loss",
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
                reason_text = "price closed below the E M A"
            else:
                reason_text = "price closed above the E M A"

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
