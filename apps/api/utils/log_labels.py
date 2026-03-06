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
    "tighter_stop": "Tighter Stop",
    "remainder_tp": "Remainder TP",
    "ema_exit": "Lost EMA",
    "lost_ema": "Lost EMA",
    "eod_close": "EOD Close",
    "manual": "Manual",
    "direction_change": "Direction Change",
    "scale_out": "Scale Out",
    "daily_loss_circuit_breaker": "Daily Loss Circuit Breaker",
}


def source_icon(source: str | None) -> str:
    """Get icon for alert source, empty string if unknown."""
    if not source:
        return ""
    return ALERT_SOURCE_ICONS.get(source.upper(), "")


_ACRONYMS = {"rth", "ema", "vwap", "fvg", "hls", "ma", "poc"}


def _title_with_acronyms(text: str) -> str:
    """Title-case with proper acronym uppercasing (RTH, EMA, etc.)."""
    words = text.replace("_", " ").split()
    return " ".join(w.upper() if w.lower() in _ACRONYMS else w.title() for w in words)


def _format_kl_tp_level(level_name: str) -> str:
    """Format KL TP level name for display.

    fvg_supply_bottom → Supply Zone Bottom
    fvg_demand_top → Demand Zone Top
    prior_rth_high → Prior RTH High
    """
    if level_name.startswith("fvg_"):
        parts = level_name[4:].split("_")  # ["supply", "bottom"]
        direction = parts[0].title() if parts else "FVG"
        edge = parts[1].title() if len(parts) > 1 else ""
        return f"{direction} Zone {edge}".strip()
    return _title_with_acronyms(level_name)


def exit_label(reason: str) -> str:
    """Get human-readable label for exit reason."""
    label = EXIT_REASON_LABELS.get(reason)
    if label:
        return label
    if reason.startswith("tp:"):
        level = reason[3:]
        if level == "custom":
            return "Custom TP"
        if level == "remainder":
            return "Remainder TP"
        return f"TP: {_format_kl_tp_level(level)}"
    # Legacy format support
    if reason.startswith("key_level_tp:"):
        level_name = reason[len("key_level_tp:") :]
        return f"KL TP: {_format_kl_tp_level(level_name)}"
    return reason.replace("_", " ").title()


def pnl_icon(profitable: bool) -> str:
    """Get trailing P&L emoji: 💰 for profit, 💸 for loss."""
    return "💰" if profitable else "💸"


def exec_context_label(*, is_backtest: bool, ibkr_mode: str | None = None) -> str:
    """Get execution context label: [BACKTEST], [LIVE], [PAPER], or [SIM]."""
    if is_backtest:
        return "[BACKTEST]"
    if ibkr_mode == "live":
        return "[LIVE]"
    if ibkr_mode == "paper":
        return "[PAPER]"
    return "[SIM]"
