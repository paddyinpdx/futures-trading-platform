"""
Pure statistics computation functions.

These are pure functions with no dependencies - they take data and return computed stats.
Used by both TradeStatsService and the backtester.
"""

import json
from datetime import datetime, tzinfo
from uuid import UUID

from domain.types import (
    QualificationBreakdownDict,
    SkipReasonDetail,
    SkipReasonSourceDetail,
    SourcePerformanceDict,
    SourceQualBreakdownDict,
    TagAnalysisDict,
    TimeOfDayAnalysisDict,
    TradeExitRow,
    TradeRowWithContext,
    TradeStatsDict,
)
from utils.instruments import get_contract_multiplier, get_trade_pnl_dollars


def compute_max_drawdown(
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]] | None = None,
    dollar_per_point: float | None = None,
) -> dict[str, float | None]:
    """Compute max intraday drawdown from trade/exit P&L sequence.

    Iterates trade close and partial exit events in chronological order,
    tracking cumulative P&L and recording the most negative point.

    Args:
        trades: Closed trades (must have closed_at and pnl_dollars)
        exits_by_trade: Optional partial exit records per trade
        dollar_per_point: Optional divisor (multiplier * quantity) for points conversion

    Returns:
        Dict with max_drawdown (dollars, negative or 0) and optionally max_drawdown_points.
    """
    events: list[tuple[float, float]] = []  # (timestamp_ms, pnl_dollars)

    for trade in trades:
        trade_id = trade.get("id")
        closed_at = trade.get("closed_at")
        if closed_at is None:
            continue

        exits = exits_by_trade.get(trade_id, []) if exits_by_trade and trade_id else []

        if exits:
            ticker = trade.get("ticker", "")
            multiplier = get_contract_multiplier(ticker) if ticker else 1
            for exit_rec in exits:
                exit_ts = exit_rec.get("closed_at")
                exit_pnl = (
                    float(exit_rec.get("pnl_points") or 0)
                    * multiplier
                    * exit_rec.get("quantity", 1)
                )
                if exit_ts is not None:
                    ts_ms = exit_ts.timestamp() * 1000
                    events.append((ts_ms, exit_pnl))
        else:
            ts_ms = closed_at.timestamp() * 1000
            pnl = get_trade_pnl_dollars(trade)
            events.append((ts_ms, pnl))

    if not events:
        result: dict[str, float | None] = {"max_drawdown": 0.0}
        if dollar_per_point:
            result["max_drawdown_points"] = 0.0
        return result

    events.sort(key=lambda e: e[0])

    cumulative = 0.0
    max_drawdown = 0.0
    for _, pnl in events:
        cumulative = round(cumulative + pnl, 2)
        if cumulative < max_drawdown:
            max_drawdown = cumulative

    result = {"max_drawdown": round(max_drawdown, 2)}
    if dollar_per_point:
        result["max_drawdown_points"] = round(max_drawdown / dollar_per_point, 1)
    return result


def compute_exit_breakdown(
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]] | None = None,
) -> dict[str, int]:
    """
    Compute exit type breakdown from individual exit records.

    When exits_by_trade is provided, counts every individual exit (accurate for
    trades with partial exits). Falls back to injected trade-level exit_reason if exits not provided.

    Args:
        trades: List of trade dicts (used as fallback or for trade IDs)
        exits_by_trade: Optional dict mapping trade_id -> list of exit records

    Returns:
        Dict mapping exit_reason to count, e.g. {"target_1": 3, "stop_loss": 2}
    """
    breakdown: dict[str, int] = {}

    if exits_by_trade:
        # Count every individual exit reason from trade_exits
        for trade in trades:
            trade_id = trade.get("id")
            if trade_id is None:
                continue
            exits = exits_by_trade.get(trade_id, [])
            for exit_record in exits:
                reason = exit_record.get("exit_reason")
                if reason:
                    breakdown[reason] = breakdown.get(reason, 0) + 1
    else:
        # Fallback: use injected trade-level exit_reason (when exits_by_trade not provided)
        for trade in trades:
            # exit_reason may be injected into the trade dict at runtime
            # (not part of TradeRow TypedDict since column was dropped)
            reason = str(trade.get("exit_reason") or "")
            if reason:
                breakdown[reason] = breakdown.get(reason, 0) + 1

    return breakdown


def compute_source_breakdown(trades: list[TradeRowWithContext]) -> dict[str, int]:
    """
    Compute trade count breakdown by alert source (e.g., REV, MAC, ORB).

    Args:
        trades: List of trade dicts with 'alert_source' field

    Returns:
        Dict mapping source to count, e.g. {"REV": 3, "MAC": 2}
    """
    breakdown: dict[str, int] = {}
    for trade in trades:
        source = trade.get("alert_source") or ("Manual" if trade.get("manual") else "Unknown")
        if source in _REMOVED_SOURCES:
            continue
        breakdown[source] = breakdown.get(source, 0) + 1
    return breakdown


def compute_tag_analysis(trades: list[TradeRowWithContext]) -> dict[str, TagAnalysisDict]:
    """
    Compute performance breakdown by trade tags.

    Args:
        trades: List of trade dicts with 'tags' (comma-separated string) and 'pnl_pct', 'pnl_dollars'

    Returns:
        Dict mapping tag to {count, wins, total_pnl}
    """
    tag_stats: dict[str, TagAnalysisDict] = {}
    for trade in trades:
        tags_str = trade.get("tags") or ""
        tags_list = [t.strip() for t in tags_str.split(",") if t.strip()]
        for tag in tags_list:
            if tag not in tag_stats:
                tag_stats[tag] = {"count": 0, "wins": 0, "total_pnl": 0.0}
            tag_stats[tag]["count"] += 1
            pnl_pts = float(trade.get("pnl_points") or 0)
            if pnl_pts > 0:
                tag_stats[tag]["wins"] += 1
            tag_stats[tag]["total_pnl"] += get_trade_pnl_dollars(trade)

    # Round total_pnl
    for tag in tag_stats:
        tag_stats[tag]["total_pnl"] = round(tag_stats[tag]["total_pnl"], 2)

    return tag_stats


def calc_points_for_trade(t: TradeRowWithContext) -> float:
    """Calculate points for a single trade.

    Now simply returns pnl_points directly — the DB stores the weighted
    average per-contract P&L in points.
    """
    return float(t.get("pnl_points") or 0)


def compute_source_performance(
    trades: list[TradeRowWithContext],
) -> dict[str, SourcePerformanceDict]:
    """Compute performance breakdown by alert source (REV, MAC, ORB, etc.).

    Args:
        trades: List of trade dicts with 'alert_source', 'pnl_pct', 'pnl_dollars'

    Returns:
        Dict mapping source to performance stats
    """
    accum: dict[str, dict[str, float]] = {}

    for trade in trades:
        source = trade.get("alert_source") or ("Manual" if trade.get("manual") else "Unknown")
        if source in _REMOVED_SOURCES:
            continue
        if source not in accum:
            accum[source] = {
                "count": 0,
                "wins": 0,
                "losses": 0,
                "total_pnl": 0.0,
                "total_points": 0.0,
            }

        accum[source]["count"] += 1
        pnl_pts = float(trade.get("pnl_points") or 0)
        if pnl_pts > 0:
            accum[source]["wins"] += 1
        elif pnl_pts < 0:
            accum[source]["losses"] += 1
        accum[source]["total_pnl"] += get_trade_pnl_dollars(trade)
        accum[source]["total_points"] += calc_points_for_trade(trade)

    result: dict[str, SourcePerformanceDict] = {}
    for source, stats in accum.items():
        count = int(stats["count"])
        wins = int(stats["wins"])
        losses = int(stats["losses"])
        decided = wins + losses
        total_pnl = stats["total_pnl"]
        total_points = stats["total_points"]
        result[source] = {
            "count": count,
            "wins": wins,
            "losses": losses,
            "win_rate": round(100 * wins / decided) if decided > 0 else 0.0,
            "total_pnl": round(total_pnl, 2),
            "avg_pnl": round(total_pnl / count, 2) if count > 0 else 0.0,
            "total_points": round(total_points, 2),
            "avg_points": round(total_points / count, 2) if count > 0 else 0.0,
        }

    return result


def compute_time_of_day_analysis(
    trades: list[TradeRowWithContext],
    display_tz: tzinfo | None = None,
) -> dict[str, TimeOfDayAnalysisDict]:
    """
    Compute performance breakdown by hour of day.

    Args:
        trades: List of trade dicts with 'opened_at', 'pnl_pct', 'pnl_dollars'
        display_tz: Timezone to convert opened_at to before extracting hour.
            If None, uses the raw timestamp (UTC from DB).

    Returns:
        Dict mapping hour (e.g. "06:00") to {count, wins, win_rate, total_pnl, avg_pnl}
    """
    # Intermediate accumulators
    time_accum: dict[str, dict[str, float]] = {}
    source_accum: dict[str, dict[str, int]] = {}

    for trade in trades:
        opened_at = trade.get("opened_at")
        if not opened_at:
            continue

        # Parse datetime
        if isinstance(opened_at, str):
            entry_time = datetime.fromisoformat(opened_at)
        else:
            entry_time = opened_at

        # Convert to display timezone before extracting hour
        if display_tz is not None:
            entry_time = entry_time.astimezone(display_tz)

        hour = entry_time.strftime("%H:00")

        if hour not in time_accum:
            time_accum[hour] = {"count": 0, "wins": 0, "total_pnl": 0.0, "total_points": 0.0}
            source_accum[hour] = {}

        time_accum[hour]["count"] += 1
        if float(trade.get("pnl_points") or 0) > 0:
            time_accum[hour]["wins"] += 1
        time_accum[hour]["total_pnl"] += get_trade_pnl_dollars(trade)
        time_accum[hour]["total_points"] += calc_points_for_trade(trade)
        src = str(trade.get("alert_source") or ("Manual" if trade.get("manual") else "Unknown"))
        source_accum[hour][src] = source_accum[hour].get(src, 0) + 1

    # Compute derived stats
    result: dict[str, TimeOfDayAnalysisDict] = {}
    for hour, stats in time_accum.items():
        count = int(stats["count"])
        wins = int(stats["wins"])
        total_pnl = stats["total_pnl"]
        total_points = stats["total_points"]
        result[hour] = {
            "count": count,
            "wins": wins,
            "win_rate": round(100 * wins / count) if count > 0 else 0.0,
            "total_pnl": round(total_pnl, 2),
            "avg_pnl": round(total_pnl / count, 2) if count > 0 else 0.0,
            "total_points": round(total_points, 2),
            "avg_points": round(total_points / count, 2) if count > 0 else 0.0,
            "by_source": source_accum.get(hour, {}),
        }

    return result


def compute_full_trade_stats(
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]] | None = None,
    display_tz: tzinfo | None = None,
) -> TradeStatsDict:
    """
    Compute comprehensive statistics from a list of trades.

    This is the SINGLE SOURCE OF TRUTH for all trade statistics.
    Used by backtest results, dashboard, and any other view needing trade stats.

    Win rate = wins / (wins + losses). Trades with 0 P&L don't count either way.

    Args:
        trades: List of trade dicts (from trades table)

    Returns:
        Dict with all computed statistics
    """
    if not trades:
        return {
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": 0.0,
            "total_pnl_dollars": 0.0,
            "total_points": 0.0,
            "avg_win_dollars": 0.0,
            "avg_loss_dollars": 0.0,
            "profit_factor": 0.0,
            "exit_breakdown": {},
            "source_breakdown": {},
            "source_performance": {},
            "tag_analysis": {},
            "time_of_day_analysis": {},
        }

    # Categorize: wins (pnl > 0), losses (pnl < 0)
    wins = [t for t in trades if float(t.get("pnl_points") or 0) > 0]
    losses = [t for t in trades if float(t.get("pnl_points") or 0) < 0]

    total_pnl = sum(get_trade_pnl_dollars(t) for t in trades)
    gross_wins = sum(get_trade_pnl_dollars(t) for t in wins)
    gross_losses = abs(sum(get_trade_pnl_dollars(t) for t in losses))

    total_points = sum(calc_points_for_trade(t) for t in trades)

    # Win rate: wins vs losses (0 P&L trades don't count either way)
    decided_trades = len(wins) + len(losses)
    win_rate = round(100 * len(wins) / decided_trades, 1) if decided_trades > 0 else 0.0

    return {
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": win_rate,
        "total_pnl_dollars": round(total_pnl, 2),
        "total_points": round(total_points, 2),
        "avg_win_dollars": round(gross_wins / len(wins), 2) if wins else 0.0,
        "avg_loss_dollars": round(gross_losses / len(losses), 2) if losses else 0.0,
        "profit_factor": round(gross_wins / gross_losses, 2) if gross_losses > 0 else 0.0,
        "exit_breakdown": compute_exit_breakdown(trades, exits_by_trade),
        "source_breakdown": compute_source_breakdown(trades),
        "source_performance": compute_source_performance(trades),
        "tag_analysis": compute_tag_analysis(trades),
        "time_of_day_analysis": compute_time_of_day_analysis(trades, display_tz=display_tz),
    }


_REMOVED_SOURCES = {"FVGMO", "ORB", "HLS"}


def compute_qualification_breakdown(
    qual_outcomes: list[tuple[str, str, str | None, str]],
) -> QualificationBreakdownDict:
    """Compute full qualification funnel from all outcomes (trade, skip, exit_only).

    Args:
        qual_outcomes: List of (source, action, skip_reason, date_str) tuples
            from get_full_qual_snapshot().

    Returns:
        Breakdown dict with total alerts, by_action, by_source (with per-action counts
        and skip_reasons), by_skip_reason, and per_day totals.
    """
    by_action: dict[str, int] = {}
    # Per-source accumulators: [total, trade, skip, exit_only]
    source_counts: dict[str, list[int]] = {}
    source_skip_reasons: dict[str, dict[str, int]] = {}
    per_day: dict[str, int] = {}

    # Skip detail: reason → source → date → count
    skip_raw: dict[str, dict[str, dict[str, int]]] = {}

    action_idx = {"trade": 1, "skip": 2, "exit_only": 3}

    for source, action, skip_reason, date_str in qual_outcomes:
        if source in _REMOVED_SOURCES:
            continue

        by_action[action] = by_action.get(action, 0) + 1

        if source not in source_counts:
            source_counts[source] = [0, 0, 0, 0]  # total, trade, skip, exit_only
            source_skip_reasons[source] = {}
        source_counts[source][0] += 1
        idx = action_idx.get(action)
        if idx is not None:
            source_counts[source][idx] += 1

        if action == "skip" and skip_reason:
            source_skip_reasons[source][skip_reason] = (
                source_skip_reasons[source].get(skip_reason, 0) + 1
            )
            # Build reason → source → date → count
            if skip_reason not in skip_raw:
                skip_raw[skip_reason] = {}
            if source not in skip_raw[skip_reason]:
                skip_raw[skip_reason][source] = {}
            skip_raw[skip_reason][source][date_str] = (
                skip_raw[skip_reason][source].get(date_str, 0) + 1
            )

        if date_str:
            per_day[date_str] = per_day.get(date_str, 0) + 1

    typed_by_source: dict[str, SourceQualBreakdownDict] = {}
    for src_name, counts in source_counts.items():
        typed_by_source[src_name] = {
            "total": counts[0],
            "trade": counts[1],
            "skip": counts[2],
            "exit_only": counts[3],
            "skip_reasons": source_skip_reasons.get(src_name, {}),
        }

    # Build skip_detail from skip_raw
    skip_detail: dict[str, SkipReasonDetail] = {}
    for reason, sources in skip_raw.items():
        reason_total = 0
        by_source: dict[str, SkipReasonSourceDetail] = {}
        for src, dates in sources.items():
            src_total = sum(dates.values())
            reason_total += src_total
            by_source[src] = {"total": src_total, "dates": dates}
        skip_detail[reason] = {"total": reason_total, "by_source": by_source}

    return {
        "total_alerts": len(qual_outcomes),
        "by_action": by_action,
        "by_source": typed_by_source,
        "skip_detail": skip_detail,
        "per_day": per_day,
    }


def compute_fvgrev_entry_breakdown(
    trades: list[TradeRowWithContext],
) -> dict[str, object] | None:
    """Compute FVGREV entry type breakdown from trades.

    Extracts fvgrev_retracement_level from exit_settings to categorize
    FVGREV trades as immediate (no fib), limit (with fib level), or pending.

    Returns None if no FVGREV trades exist.
    """
    fvgrev_trades = [t for t in trades if t.get("alert_source") == "FVGREV"]
    if not fvgrev_trades:
        return None

    immediate = 0
    limit_by_level: dict[str, int] = {}
    pending = 0

    for trade in fvgrev_trades:
        exit_settings = trade.get("exit_settings")
        if isinstance(exit_settings, str):
            exit_settings = json.loads(exit_settings)

        fib_level = (
            exit_settings.get("fvgrev_retracement_level")
            if isinstance(exit_settings, dict)
            else None
        )
        status = trade.get("status")

        if fib_level is not None:
            key = str(fib_level)
            limit_by_level[key] = limit_by_level.get(key, 0) + 1
        elif status == "pending":
            pending += 1
        else:
            immediate += 1

    result: dict[str, object] = {
        "total": len(fvgrev_trades),
        "immediate": immediate,
        "limit": limit_by_level,
    }
    if pending:
        result["pending"] = pending
    return result


def compute_max_open_trades(trades: list[TradeRowWithContext]) -> int:
    """Sweep line over opened_at/closed_at to find max concurrent open trades.

    Args:
        trades: List of trade dicts with opened_at and optionally closed_at.

    Returns:
        Maximum number of trades open at any point in time.
    """
    events: list[tuple[datetime, int]] = []
    for t in trades:
        opened = t.get("opened_at")
        closed = t.get("closed_at")
        if opened:
            events.append((opened, 1))
        if closed:
            events.append((closed, -1))

    if not events:
        return 0

    # Sort by timestamp; at same timestamp, process closes (-1) before opens (+1)
    events.sort(key=lambda e: (e[0], e[1]))

    current = 0
    max_open = 0
    for _, delta in events:
        current += delta
        max_open = max(max_open, current)

    return max_open
