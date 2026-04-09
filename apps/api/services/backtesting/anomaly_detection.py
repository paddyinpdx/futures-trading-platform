"""
Post-backtest anomaly detection.

Validates that backtest trade outcomes are consistent with the config snapshot.
Each check is a pure function: (config, trades, exits) -> list[Anomaly].

Run after trade data is finalized but before DB flush, so the backtest cache
is still available for querying via repository methods.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, TypeAlias

from domain.types import TradeExitRow, TradeRowWithContext
from utils.logger import log_info, log_warning

if TYPE_CHECKING:
    from schemas.trading_profiles import ProfileSettings

TradeDict: TypeAlias = TradeRowWithContext
ExitDict: TypeAlias = TradeExitRow


@dataclass
class Anomaly:
    """A detected config/behavior inconsistency."""

    check: str
    severity: str  # "error" or "warning"
    message: str
    trade_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "check": self.check,
            "severity": self.severity,
            "message": self.message,
        }
        if self.trade_ids:
            d["trade_ids"] = self.trade_ids
        return d


def _check_rev_dc_exit(
    settings: ProfileSettings,
    trades: list[TradeDict],
    exits: list[ExitDict],
) -> list[Anomaly]:
    """If rev_dc_exit_enabled=false, no FVGREV trades should have rev_direction_change exits."""
    from schemas.trading_profiles import FVGREVAlertTypeConfig

    fvgrev_cfg = settings.qualification.alert_types.fvgrev
    if not isinstance(fvgrev_cfg, FVGREVAlertTypeConfig):
        return []
    if fvgrev_cfg.rev_dc_exit_enabled:
        return []

    # Find FVGREV trades that were closed with rev_direction_change
    fvgrev_trade_ids = {str(t["id"]) for t in trades if t.get("alert_source") == "FVGREV"}
    violating = []
    for ex in exits:
        tid = str(ex.get("trade_id", ""))
        if tid in fvgrev_trade_ids and ex.get("exit_reason") == "rev_direction_change":
            violating.append(tid[:8])

    if violating:
        return [
            Anomaly(
                check="rev_dc_exit_disabled",
                severity="error",
                message=f"rev_dc_exit_enabled=false but {len(violating)} FVGREV trade(s) "
                f"closed with rev_direction_change: {', '.join(violating)}",
                trade_ids=violating,
            )
        ]
    return []


def _check_disabled_types_producing_trades(
    settings: ProfileSettings,
    trades: list[TradeDict],
    _exits: list[ExitDict],
) -> list[Anomaly]:
    """Disabled alert types should not produce trades."""
    anomalies: list[Anomaly] = []
    at = settings.qualification.alert_types

    type_source_map = {
        "rev": {"REV", "REVM"},
        "fvgrev": {"FVGREV"},
        "mac": {"MAC"},
    }

    for type_name, sources in type_source_map.items():
        cfg = getattr(at, type_name, None)
        if cfg and not cfg.enabled:
            violating = [
                str(t["id"])[:8]
                for t in trades
                if t.get("alert_source") in sources and t.get("status") == "closed"
            ]
            if violating:
                anomalies.append(
                    Anomaly(
                        check=f"disabled_{type_name}_produced_trades",
                        severity="error",
                        message=f"{type_name} is disabled but {len(violating)} trade(s) "
                        f"were opened from {sources}: {', '.join(violating[:5])}",
                        trade_ids=violating,
                    )
                )

    # BBREV: check enabled flag
    if hasattr(at, "bbrev") and not at.bbrev.enabled:
        bbrev_trades = [
            str(t["id"])[:8]
            for t in trades
            if (t.get("alert_source") or "").startswith("BBREV") and t.get("status") == "closed"
        ]
        if bbrev_trades:
            anomalies.append(
                Anomaly(
                    check="disabled_bbrev_produced_trades",
                    severity="error",
                    message=f"bbrev is disabled but {len(bbrev_trades)} trade(s) were opened",
                    trade_ids=bbrev_trades,
                )
            )

    return anomalies


def _check_contract_limits(
    settings: ProfileSettings,
    trades: list[TradeDict],
    exits: list[ExitDict],
) -> list[Anomaly]:
    """Check that max open contracts were never exceeded."""
    from utils.time import to_pt

    max_rth = settings.management.max_open_contracts_rth
    max_on = settings.management.max_open_contracts_overnight
    if not max_rth and not max_on:
        return []

    # Build timeline: opens use initial_quantity, closes use actual exit quantities
    events: list[tuple[datetime, str, int]] = []
    for t in trades:
        qty = t.get("initial_quantity") or t.get("quantity", 1)
        opened = t.get("opened_at")
        if opened:
            events.append((opened, "open", qty))

    for ex in exits:
        closed_at = ex.get("closed_at")
        qty = int(ex.get("quantity", 1))
        if closed_at:
            events.append((closed_at, "close", qty))

    events.sort(key=lambda e: e[0])

    open_contracts = 0
    max_seen = 0
    worst_time = None
    for ts, action, qty in events:
        if action == "open":
            open_contracts += qty
        else:
            open_contracts -= qty
        if open_contracts > max_seen:
            max_seen = open_contracts
            worst_time = ts

    anomalies: list[Anomaly] = []
    if max_rth and max_seen > max_rth:
        time_str = ""
        if worst_time:
            pt = to_pt(worst_time)
            time_str = f" (at {pt.strftime('%H:%M PT')})"
            if not (6 <= pt.hour < 13 or (pt.hour == 13 and pt.minute == 0)):
                return anomalies

        anomalies.append(
            Anomaly(
                check="max_contracts_exceeded",
                severity="warning",
                message=f"Peak open contracts: {max_seen}, limit RTH={max_rth}{time_str}",
            )
        )

    return anomalies


def _check_window_violations(
    settings: ProfileSettings,
    trades: list[TradeDict],
    _exits: list[ExitDict],
) -> list[Anomaly]:
    """Trades opened outside their allowed windows (unless quality-bypassed)."""
    from utils.time import to_pt

    at = settings.qualification.alert_types
    anomalies: list[Anomaly] = []

    source_config_map = {
        "REV": ("rev", at.rev if hasattr(at, "rev") else None),
        "REVM": ("rev", at.rev if hasattr(at, "rev") else None),
        "FVGREV": ("fvgrev", at.fvgrev if hasattr(at, "fvgrev") else None),
        "MAC": ("mac", at.mac if hasattr(at, "mac") else None),
    }

    for t in trades:
        source = t.get("alert_source", "")
        if source not in source_config_map:
            continue

        type_name, cfg = source_config_map[source]
        if not cfg or not cfg.enabled:
            continue
        windows = cfg.allowed_windows or []
        enabled_windows = [w for w in windows if w.enabled]
        if not enabled_windows:
            continue

        opened = t.get("opened_at")
        if not opened:
            continue

        pt_time = to_pt(opened)
        time_str = pt_time.strftime("%H:%M")
        in_window = False
        for w in enabled_windows:
            start = w.start
            end = w.end
            if start <= end:
                if start <= time_str <= end:
                    in_window = True
                    break
            else:  # Overnight window (e.g., 15:00-06:30)
                if time_str >= start or time_str <= end:
                    in_window = True
                    break

        if not in_window:
            anomalies.append(
                Anomaly(
                    check=f"window_violation_{type_name}",
                    severity="warning",
                    message=f"{source} trade {str(t['id'])[:8]} opened at {time_str} PT, "
                    f"outside allowed windows",
                    trade_ids=[str(t["id"])[:8]],
                )
            )

    return anomalies


ALL_CHECKS = [
    _check_rev_dc_exit,
    _check_disabled_types_producing_trades,
    _check_contract_limits,
    _check_window_violations,
]


async def detect_anomalies(
    settings: ProfileSettings,
    trades: list[TradeDict],
    exits: list[ExitDict],
) -> list[dict[str, object]]:
    """Run all anomaly checks and return results.

    Args:
        settings: Profile settings from config_snapshot.
        trades: All trades for the backtest run.
        exits: All trade_exits for the backtest run.

    Returns:
        List of anomaly dicts for storing in summary JSONB.
    """
    anomalies: list[Anomaly] = []
    for check_fn in ALL_CHECKS:
        anomalies.extend(check_fn(settings, trades, exits))

    if anomalies:
        error_count = sum(1 for a in anomalies if a.severity == "error")
        warn_count = sum(1 for a in anomalies if a.severity == "warning")
        log_warning(f"Anomaly detection: {error_count} error(s), {warn_count} warning(s)")
        for a in anomalies:
            icon = "🔴" if a.severity == "error" else "🟡"
            log_info(f"  {icon} [{a.check}] {a.message}")
    else:
        log_info("Anomaly detection: no anomalies found ✓")

    return [a.to_dict() for a in anomalies]
