"""
Shared log formatting labels for trade lifecycle events.

Used by trade_service.py (canonical log point) and subscribers (partial close, alerts).
Pure data + pure functions — no I/O, no state.
"""

# Alert source → icon (from ALERT_TYPE_MAP in apps/web/src/utils/alertTypes.ts)
ALERT_SOURCE_ICONS: dict[str, str] = {
    "FVGREV": "🔷",
    "PWR": "💥",
    "PIN": "📍",
    "VREV": "🔁",
    "RCLM": "🔄",
    "BBREV_CROSS": "🪃",
    "BBREV_CROSS_SPX": "⚡",
    "BBREV_DIV_SPX": "↗️",
}

# Exit reason → label (from formatExitReason in apps/web/src/utils/exitReasons.ts)
EXIT_REASON_LABELS: dict[str, str] = {
    "target": "Take Profit",
    "stop_loss": "Stop Loss",
    "tighten_on_in_profit": "Tighten on In-Profit",
    "tighten_on_tp": "Tighten on TP",
    "pre_on_flat": "Pre-ON Flat",
    "friday_flat": "Friday Flat",
    "manual": "Manual",
    "direction_change": "Direction Change",
    "fvgrev_direction_change": "FVGREV Direction Change",
    "bbrev_direction_change": "BBREV Direction Change",
    "power_direction_change": "PWR Direction Change",
    "stale_trade_be": "Stale Trade Breakeven",
    "partial_close": "Partial Close",
    "daily_loss_circuit_breaker": "Daily Loss Circuit Breaker",
    "close_eod_due_to_margin_reqts": "EOD Margin Trim",
}


def source_icon(source: str | None) -> str:
    """Get icon for alert source, empty string if unknown."""
    if not source:
        return ""
    return ALERT_SOURCE_ICONS.get(source.upper(), "")


_ACRONYMS = {"rth", "ema", "vwap", "fvg", "fvgrev", "ma", "poc", "tp", "pwr", "bbrev"}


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
    return _title_with_acronyms(reason)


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
