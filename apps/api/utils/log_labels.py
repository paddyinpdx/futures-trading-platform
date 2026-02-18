"""
Shared log formatting labels for trade lifecycle events.

Used by trade_service.py (canonical log point) and subscribers (scale-out, alerts).
Pure data + pure functions — no I/O, no state.
"""

# Alert source → icon (from ALERT_TYPE_MAP in apps/web/src/utils/alertTypes.ts)
ALERT_SOURCE_ICONS: dict[str, str] = {
    "REV": "🔃",
    "REVM": "🔃",
    "MAC": "⚡",
    "ORB": "💥",
    "HLS": "📍",
    "FVGREV": "🔷",
    "FVGMO": "🔶",
}

# Exit reason → label (from formatExitReason in apps/web/src/utils/exitReasons.ts)
EXIT_REASON_LABELS: dict[str, str] = {
    "target": "Take Profit",
    "stop_loss": "Stop Loss",
    "breakeven": "BE Stop",
    "breakeven_exit": "BE Stop",
    "trailing_stop": "Trailing Stop",
    "ema_exit": "Lost EMA",
    "lost_ema": "Lost EMA",
    "eod_close": "EOD Close",
    "manual": "Manual",
    "direction_change": "Direction Change",
    "target_1": "Target 1",
    "target_2": "Target 2",
    "target_3": "Target 3",
    "runner_be_exit": "Runner BE Stop",
    "scale_out": "Scale Out",
    "daily_loss_circuit_breaker": "Daily Loss Circuit Breaker",
}

# Exit reason → emoji (matches frontend color semantics from exitReasons.ts)
EXIT_REASON_ICONS: dict[str, str] = {
    "target": "🎯",
    "stop_loss": "🛑",
    "breakeven": "⚖️",
    "breakeven_exit": "⚖️",
    "trailing_stop": "📐",
    "ema_exit": "📉",
    "lost_ema": "📉",
    "eod_close": "🕐",
    "direction_change": "🔄",
    "manual": "✋",
    "target_1": "🎯",
    "target_2": "🎯",
    "target_3": "🎯",
    "runner_be_exit": "⚖️",
    "scale_out": "📤",
    "daily_loss_circuit_breaker": "🚨",
}


def source_icon(source: str | None) -> str:
    """Get icon for alert source, empty string if unknown."""
    if not source:
        return ""
    return ALERT_SOURCE_ICONS.get(source.upper(), "")


def exit_label(reason: str) -> str:
    """Get human-readable label for exit reason."""
    return EXIT_REASON_LABELS.get(reason, reason.replace("_", " ").title())


def exit_reason_icon(reason: str) -> str:
    """Get emoji icon for exit reason (leading icon on close/scale-out lines)."""
    return EXIT_REASON_ICONS.get(reason, "❓")


def pnl_icon(profitable: bool) -> str:
    """Get trailing P&L emoji: 💰 for profit, 💸 for loss."""
    return "💰" if profitable else "💸"


def exec_context_label(*, is_backtest: bool, live_trading: bool) -> str:
    """Get execution context label: [BACKTEST], [LIVE], or [SIM]."""
    if is_backtest:
        return "[BACKTEST]"
    if live_trading:
        return "[LIVE]"
    return "[SIM]"
