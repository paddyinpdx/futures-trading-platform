"""Backtest trade anomaly detection.

Lightweight sanity checks that flag suspicious trades in backtest results.
Pure functions — no DB, no async, trivially testable.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional
from uuid import UUID

from domain.types import TradeExitRow, TradeRowWithContext

_ANOMALY_THRESHOLD = 1.25
# 3 days. Legit overnight / multi-session holds (the strategy carries trades on
# weeknights, flat by Friday) routinely exceed 24h, so 24h flagged real winners
# as anomalies. A genuinely stuck trade — e.g. the 2026-06-02 close-time bug
# that left trades "open" for 50-100 days — is what this is meant to catch.
_MAX_DURATION_HOURS = 72.0
_PNL_MISMATCH_TOLERANCE = 1.0


class AnomalyType(str, Enum):
    TIMESTAMP = "timestamp"
    DURATION = "duration"
    DRAWDOWN = "drawdown"
    PEAK = "peak"
    DUPLICATE = "duplicate"
    PNL_MISMATCH = "pnl_mismatch"


@dataclass(frozen=True)
class TradeAnomaly:
    trade_id: UUID
    anomaly_type: AnomalyType
    message: str


@dataclass
class AnomalyReport:
    anomalies_by_trade: dict[UUID, list[TradeAnomaly]] = field(default_factory=dict)
    total_count: int = 0
    flagged_trade_ids: set[UUID] = field(default_factory=set)


def _parse_exit_settings(trade: TradeRowWithContext) -> dict:  # type: ignore[type-arg]
    """Parse exit_settings JSONB from a trade row."""
    es = trade.get("exit_settings")
    if isinstance(es, str):
        es = json.loads(es)
    return es if isinstance(es, dict) else {}


def _stop_distance_pts(trade: TradeRowWithContext) -> Optional[float]:
    """Compute stop distance in points from exit_settings."""
    es = _parse_exit_settings(trade)
    sl = es.get("stop_loss")
    if not isinstance(sl, dict):
        return None
    stop_price = sl.get("price")
    if stop_price is None:
        return None
    entry = float(trade.get("entry_price", 0) or 0)
    if entry == 0:
        return None
    return abs(entry - float(stop_price))


def _max_tp_distance_pts(trade: TradeRowWithContext) -> Optional[float]:
    """Compute largest TP target distance in points from exit_settings.

    Only considers targets with quantity > 0 — remainder targets (quantity=0)
    don't close contracts, so price running past them isn't anomalous.
    """
    es = _parse_exit_settings(trade)
    targets = es.get("targets")
    if not isinstance(targets, list) or not targets:
        return None
    max_pts = 0.0
    for t in targets:
        qty = t.get("quantity", 0)
        if not isinstance(qty, (int, float)) or qty <= 0:
            continue
        pts = t.get("points")
        if isinstance(pts, (int, float)) and pts > max_pts:
            max_pts = pts
    return max_pts if max_pts > 0 else None


def check_timestamp(trade: TradeRowWithContext) -> Optional[TradeAnomaly]:
    opened = trade.get("opened_at")
    closed = trade.get("closed_at")
    if isinstance(opened, datetime) and isinstance(closed, datetime) and closed < opened:
        return TradeAnomaly(
            trade_id=trade["id"],
            anomaly_type=AnomalyType.TIMESTAMP,
            message=f"closed_at ({closed}) before opened_at ({opened})",
        )
    return None


def check_duration(trade: TradeRowWithContext) -> Optional[TradeAnomaly]:
    opened = trade.get("opened_at")
    closed = trade.get("closed_at")
    if not isinstance(opened, datetime) or not isinstance(closed, datetime):
        return None
    hours = (closed - opened).total_seconds() / 3600.0
    if hours > _MAX_DURATION_HOURS:
        return TradeAnomaly(
            trade_id=trade["id"],
            anomaly_type=AnomalyType.DURATION,
            message=f"held {hours / 24:.1f} days exceeds {_MAX_DURATION_HOURS / 24:.0f}d max",
        )
    return None


def check_drawdown(trade: TradeRowWithContext) -> Optional[TradeAnomaly]:
    dd = float(trade.get("max_drawdown_pts", 0) or 0)
    if dd == 0:
        return None
    stop_dist = _stop_distance_pts(trade)
    if stop_dist is None or stop_dist == 0:
        return None
    if dd > stop_dist * _ANOMALY_THRESHOLD:
        return TradeAnomaly(
            trade_id=trade["id"],
            anomaly_type=AnomalyType.DRAWDOWN,
            message=f"drawdown {dd:.1f}pts > {_ANOMALY_THRESHOLD}x stop ({stop_dist:.1f}pts)",
        )
    return None


def _all_targets_filled(trade: TradeRowWithContext) -> bool:
    es = _parse_exit_settings(trade)
    targets = es.get("targets")
    if not isinstance(targets, list):
        return False
    real_targets = [t for t in targets if isinstance(t, dict) and t.get("quantity", 0) > 0]
    if not real_targets:
        return False
    return all(t.get("status") == "filled" for t in real_targets)


def check_peak(trade: TradeRowWithContext) -> Optional[TradeAnomaly]:
    peak = float(trade.get("peak_pnl_pts", 0) or 0)
    if peak == 0:
        return None
    # If all TP targets filled, price running past is expected
    if _all_targets_filled(trade):
        return None
    max_tp = _max_tp_distance_pts(trade)
    if max_tp is None or max_tp == 0:
        return None
    if peak > max_tp * _ANOMALY_THRESHOLD:
        return TradeAnomaly(
            trade_id=trade["id"],
            anomaly_type=AnomalyType.PEAK,
            message=f"peak {peak:.1f}pts > {_ANOMALY_THRESHOLD}x largest TP ({max_tp:.1f}pts)",
        )
    return None


def check_duplicates(trades: list[TradeRowWithContext]) -> list[TradeAnomaly]:
    groups: dict[tuple[str, ...], list[UUID]] = defaultdict(list)
    for t in trades:
        qual_id = t.get("trade_alert_qualification_id")
        if qual_id is None:
            continue
        key = (
            str(qual_id),
            str(t.get("direction", "")),
            str(t.get("entry_price")),
        )
        groups[key].append(t["id"])

    anomalies: list[TradeAnomaly] = []
    for _key, trade_ids in groups.items():
        if len(trade_ids) > 1:
            for tid in trade_ids:
                anomalies.append(
                    TradeAnomaly(
                        trade_id=tid,
                        anomaly_type=AnomalyType.DUPLICATE,
                        message=f"duplicate: {len(trade_ids)} trades from same qualification",
                    )
                )
    return anomalies


def check_pnl_mismatch(
    trade: TradeRowWithContext,
    exits: list[TradeExitRow] | None = None,
) -> Optional[TradeAnomaly]:
    pnl = float(trade.get("pnl_points", 0) or 0)
    initial_qty = int(trade.get("initial_quantity", 1) or 1)
    if initial_qty == 0:
        return None

    # Compute expected P&L from trade_exits (actual fill data)
    if exits:
        total_pnl = 0.0
        for ex in exits:
            ex_pnl = float(ex.get("pnl_points", 0) or 0)
            ex_qty = int(ex.get("quantity", 0) or 0)
            total_pnl += ex_pnl * ex_qty
        expected = total_pnl / initial_qty
    else:
        # No exits — use simple entry/exit calc
        entry = float(trade.get("entry_price", 0) or 0)
        exit_price = float(trade.get("exit_price", 0) or 0)
        if entry == 0 or exit_price == 0:
            return None
        direction = trade.get("direction", "")
        if direction in ("long", "bullish"):
            expected = exit_price - entry
        elif direction in ("short", "bearish"):
            expected = entry - exit_price
        else:
            return None

    if abs(expected - pnl) > _PNL_MISMATCH_TOLERANCE:
        return TradeAnomaly(
            trade_id=trade["id"],
            anomaly_type=AnomalyType.PNL_MISMATCH,
            message=f"expected P&L {expected:.2f}pts but got {pnl:.2f}pts",
        )
    return None


def detect_anomalies(
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]] | None = None,
) -> AnomalyReport:
    """Run all anomaly checks on a list of trades."""
    report = AnomalyReport()

    per_trade_checks = [
        check_timestamp,
        check_duration,
        check_drawdown,
        check_peak,
    ]

    def _record(anomaly: TradeAnomaly) -> None:
        tid = anomaly.trade_id
        if tid not in report.anomalies_by_trade:
            report.anomalies_by_trade[tid] = []
        report.anomalies_by_trade[tid].append(anomaly)
        report.flagged_trade_ids.add(tid)
        report.total_count += 1

    for trade in trades:
        for check_fn in per_trade_checks:
            anomaly = check_fn(trade)
            if anomaly:
                _record(anomaly)

        trade_exits = (exits_by_trade or {}).get(trade["id"])
        pnl_anomaly = check_pnl_mismatch(trade, trade_exits)
        if pnl_anomaly:
            _record(pnl_anomaly)

    for anomaly in check_duplicates(trades):
        _record(anomaly)

    return report
