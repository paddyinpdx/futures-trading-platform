"""
Pure statistics computation functions.

These are pure functions with no dependencies - they take data and return computed stats.
Used by both TradeStatsService and the backtester.
"""

from datetime import datetime, tzinfo
from typing import Any
from uuid import UUID

from domain.types import (
    DisqualBreakdownDict,
    SourcePerformanceDict,
    TagAnalysisDict,
    TimeOfDayAnalysisDict,
    TradeExitRow,
    TradeRow,
    TradeRowWithContext,
    TradeStatsDict,
)
from utils.instruments import get_contract_multiplier, get_trade_pnl_dollars


def compute_equity_snapshot(
    open_trades: list[TradeRow],
    realized_pnl: float,
    current_price: float,
    multiplier: int,
) -> float:
    """Compute total equity (realized + unrealized) at a point in time.

    Args:
        open_trades: List of currently open trade dicts
        realized_pnl: Total realized P&L from closed trades and partial exits
        current_price: Current market price
        multiplier: Contract multiplier (e.g. 5 for MES)

    Returns:
        Total equity (realized + unrealized) rounded to 2 decimal places
    """
    unrealized = 0.0
    for trade in open_trades:
        entry = float(trade["entry_price"])
        rem = trade.get("remaining_quantity")
        remaining = rem if rem is not None else (trade.get("initial_quantity") or 1)
        if trade["direction"] == "long":
            unrealized += (current_price - entry) * remaining * multiplier
        else:
            unrealized += (entry - current_price) * remaining * multiplier
    return round(realized_pnl + unrealized, 2)


def compute_equity_metrics(
    curve: list[list[float]],
    dollar_per_point: float | None = None,
) -> dict[str, float | str | None]:
    """Derive max profit, max drawdown, and final P&L from equity curve.

    Max drawdown = the most negative equity value (deepest underwater point).
    This measures the worst absolute loss at any moment — the psychological
    pain of being in a hole — not the peak-to-trough decline.

    WARNING: ``final_pnl`` in the return value is the last equity curve point — it is NOT
    the authoritative P&L.  For cross-day trades (extended hours), equity curves track
    trades by opened_at per day, so cross-day P&L is lost.  Always use sum of trade
    pnl_dollars for P&L reporting.  This field exists only for internal aggregation
    by compute_aggregate_equity_metrics().

    Args:
        curve: List of [timestamp_ms, equity] pairs in chronological order
        dollar_per_point: Optional divisor (contract_multiplier * quantity) to also
            emit max_profit_points / max_drawdown_points.

    Returns:
        Dict with max_profit, max_profit_ts, max_drawdown, max_drawdown_ts, final_pnl,
        and optionally max_profit_points, max_drawdown_points.
    """
    if not curve:
        result: dict[str, float | str | None] = {
            "max_profit": 0.0,
            "max_profit_ts": None,
            "max_drawdown": 0.0,
            "max_drawdown_ts": None,
            "final_pnl": 0.0,
        }
        if dollar_per_point:
            result["max_profit_points"] = 0.0
            result["max_drawdown_points"] = 0.0
        return result

    max_profit = 0.0
    max_profit_ts: float | None = None
    max_drawdown = 0.0
    max_drawdown_ts: float | None = None

    for ts_ms, equity in curve:
        # Track max profit (highest equity)
        if equity > max_profit:
            max_profit = equity
            max_profit_ts = ts_ms

        # Track max underwater (most negative equity value)
        if equity < max_drawdown:
            max_drawdown = equity
            max_drawdown_ts = ts_ms

    final_pnl = curve[-1][1]

    result = {
        "max_profit": round(max_profit, 2),
        "max_profit_ts": max_profit_ts,
        "max_drawdown": round(max_drawdown, 2),
        "max_drawdown_ts": max_drawdown_ts,
        "final_pnl": round(final_pnl, 2),
    }
    if dollar_per_point:
        result["max_profit_points"] = round(max_profit / dollar_per_point, 1)
        result["max_drawdown_points"] = round(max_drawdown / dollar_per_point, 1)
    return result


def compute_aggregate_equity_metrics(
    daily_metrics: dict[str, dict[str, Any]],
) -> dict[str, float | str | None]:
    """Compute aggregate equity metrics across multiple days.

    Takes the best single-day peak and worst single-day drawdown across all days.
    This answers: "What's the most I was ever up/down in a single session?"

    WARNING: This function provides peak/drawdown metrics ONLY.  Do not use ``final_pnl``
    from the return value for P&L reporting — it is inaccurate for cross-day trades.
    Always compute P&L from the trades table (sum of pnl_dollars).

    Args:
        daily_metrics: Dict mapping date string -> day metrics dict.
            Each must have "max_profit", "max_drawdown", "final_pnl".
            Keys starting with "_" are skipped (e.g., "_aggregate").

    Returns:
        Dict with max_profit, max_profit_ts, max_drawdown, max_drawdown_ts, final_pnl
        (same shape as compute_equity_metrics output).
    """
    day_keys = sorted(k for k in daily_metrics if not k.startswith("_"))
    if not day_keys:
        return compute_equity_metrics([])

    best_profit = 0.0
    best_profit_ts: float | str | None = None
    best_profit_points: float | None = None
    worst_drawdown = 0.0
    worst_drawdown_ts: float | str | None = None
    worst_drawdown_points: float | None = None
    total_final_pnl = 0.0
    has_points = False

    for date_key in day_keys:
        day_data = daily_metrics[date_key]
        day_peak = float(day_data.get("max_profit") or 0)
        day_dd = float(day_data.get("max_drawdown") or 0)
        total_final_pnl += float(day_data.get("final_pnl") or 0)

        if "max_profit_points" in day_data:
            has_points = True

        if day_peak > best_profit:
            best_profit = day_peak
            best_profit_ts = day_data.get("max_profit_ts")
            best_profit_points = day_data.get("max_profit_points")

        if day_dd < worst_drawdown:
            worst_drawdown = day_dd
            worst_drawdown_ts = day_data.get("max_drawdown_ts")
            worst_drawdown_points = day_data.get("max_drawdown_points")

    result: dict[str, float | str | None] = {
        "max_profit": round(best_profit, 2),
        "max_profit_ts": best_profit_ts,
        "max_drawdown": round(worst_drawdown, 2),
        "max_drawdown_ts": worst_drawdown_ts,
        "final_pnl": round(total_final_pnl, 2),
    }
    if has_points:
        result["max_profit_points"] = best_profit_points
        result["max_drawdown_points"] = worst_drawdown_points
    return result


def compute_equity_curve_from_trades(
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]] | None = None,
) -> list[list[float]]:
    """Build a step equity curve from closed trades and their partial exits.

    Collects equity-changing events (trade closes and partial exits), sorts by
    timestamp, and computes a running cumulative P&L.

    Args:
        trades: Closed trades (must have closed_at and pnl_dollars)
        exits_by_trade: Optional partial exit records per trade

    Returns:
        List of [timestamp_ms, cumulative_equity] pairs — same shape
        that compute_equity_metrics() consumes.
    """
    events: list[tuple[float, float]] = []  # (timestamp_ms, pnl_dollars)

    for trade in trades:
        trade_id = trade.get("id")
        closed_at = trade.get("closed_at")
        if closed_at is None:
            continue

        exits = exits_by_trade.get(trade_id, []) if exits_by_trade and trade_id else []

        if exits:
            # Use individual partial exits for finer granularity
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
            # No partial exits — use the trade-level close
            ts_ms = closed_at.timestamp() * 1000
            pnl = get_trade_pnl_dollars(trade)
            events.append((ts_ms, pnl))

    if not events:
        return []

    # Sort by timestamp (stable — preserves insertion order for same ts)
    events.sort(key=lambda e: e[0])

    # Build cumulative curve
    cumulative = 0.0
    curve: list[list[float]] = []
    for ts_ms, pnl in events:
        cumulative = round(cumulative + pnl, 2)
        curve.append([ts_ms, cumulative])

    return curve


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
                    # Normalize EMA variants (e.g., "lost_5m_ema") to "ema_exit"
                    if reason.startswith("lost_") and "ema" in reason.lower():
                        reason = "ema_exit"
                    breakdown[reason] = breakdown.get(reason, 0) + 1
    else:
        # Fallback: use injected trade-level exit_reason (when exits_by_trade not provided)
        for trade in trades:
            # exit_reason may be injected into the trade dict at runtime
            # (not part of TradeRow TypedDict since column was dropped)
            reason = str(trade.get("exit_reason") or "")
            if reason:
                if reason.startswith("lost_") and "ema" in reason.lower():
                    reason = "ema_exit"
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
        source = trade.get("alert_source") or "Manual"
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
        source = trade.get("alert_source") or "Manual"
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
        src = str(trade.get("alert_source") or "Manual")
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


_REMOVED_SOURCES = {"MAC", "FVGMO", "ORB", "HLS"}


def compute_disqual_breakdown(
    qual_entries: list[tuple[str, str | None, str]],
) -> DisqualBreakdownDict:
    """Compute disqualified alert breakdown by source, reason, and day.

    Args:
        qual_entries: List of (source, skip_reason, date_str) tuples from qual batch snapshot.

    Returns:
        Breakdown dict with totals by source, reason, source×reason, and per-day counts.
    """
    by_source: dict[str, int] = {}
    by_reason: dict[str, int] = {}
    by_source_and_reason: dict[str, dict[str, int]] = {}
    per_day: dict[str, int] = {}

    for source, skip_reason, date_str in qual_entries:
        if source in _REMOVED_SOURCES:
            continue
        by_source[source] = by_source.get(source, 0) + 1
        reason = skip_reason or "unknown"
        by_reason[reason] = by_reason.get(reason, 0) + 1
        if source not in by_source_and_reason:
            by_source_and_reason[source] = {}
        by_source_and_reason[source][reason] = by_source_and_reason[source].get(reason, 0) + 1
        if date_str:
            per_day[date_str] = per_day.get(date_str, 0) + 1

    return {
        "total_disqualified": len(qual_entries),
        "by_source": by_source,
        "by_reason": by_reason,
        "by_source_and_reason": by_source_and_reason,
        "per_day": per_day,
    }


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
