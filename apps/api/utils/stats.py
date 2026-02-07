"""
Pure statistics computation functions.

These are pure functions with no dependencies - they take data and return computed stats.
Used by both TradeStatsService and the backtester.
"""

from datetime import datetime
from uuid import UUID

from domain.types import (
    TagAnalysisDict,
    TimeOfDayAnalysisDict,
    TradeExitRow,
    TradeRow,
    TradeStatsDict,
)
from utils.instruments import get_contract_multiplier


def compute_exit_breakdown(
    trades: list[TradeRow],
    exits_by_trade: dict[UUID, list[TradeExitRow]] | None = None,
) -> dict[str, int]:
    """
    Compute exit type breakdown from individual exit records.

    When exits_by_trade is provided, counts every individual exit (accurate for
    scale-out trades). Falls back to injected trade-level exit_reason if exits not provided.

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


def compute_tag_analysis(trades: list[TradeRow]) -> dict[str, TagAnalysisDict]:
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
            if float(trade.get("pnl_pct") or 0) > 0:
                tag_stats[tag]["wins"] += 1
            tag_stats[tag]["total_pnl"] += float(trade.get("pnl_dollars") or 0)

    # Round total_pnl
    for tag in tag_stats:
        tag_stats[tag]["total_pnl"] = round(tag_stats[tag]["total_pnl"], 2)

    return tag_stats


def compute_time_of_day_analysis(trades: list[TradeRow]) -> dict[str, TimeOfDayAnalysisDict]:
    """
    Compute performance breakdown by hour of day.

    Args:
        trades: List of trade dicts with 'opened_at', 'pnl_pct', 'pnl_dollars'

    Returns:
        Dict mapping hour (e.g. "09:00") to {count, wins, win_rate, total_pnl, avg_pnl}
    """
    # Intermediate accumulator with simpler structure
    time_accum: dict[str, dict[str, float]] = {}

    for trade in trades:
        opened_at = trade.get("opened_at")
        if not opened_at:
            continue

        # Parse datetime
        if isinstance(opened_at, str):
            entry_time = datetime.fromisoformat(opened_at)
        else:
            entry_time = opened_at

        hour = entry_time.strftime("%H:00")

        if hour not in time_accum:
            time_accum[hour] = {"count": 0, "wins": 0, "total_pnl": 0.0}

        time_accum[hour]["count"] += 1
        if float(trade.get("pnl_pct") or 0) > 0:
            time_accum[hour]["wins"] += 1
        time_accum[hour]["total_pnl"] += float(trade.get("pnl_dollars") or 0)

    # Compute derived stats
    result: dict[str, TimeOfDayAnalysisDict] = {}
    for hour, stats in time_accum.items():
        count = int(stats["count"])
        wins = int(stats["wins"])
        total_pnl = stats["total_pnl"]
        result[hour] = {
            "count": count,
            "wins": wins,
            "win_rate": round(100 * wins / count) if count > 0 else 0.0,
            "total_pnl": round(total_pnl, 2),
            "avg_pnl": round(total_pnl / count, 2) if count > 0 else 0.0,
        }

    return result


def compute_full_trade_stats(
    trades: list[TradeRow],
    exits_by_trade: dict[UUID, list[TradeExitRow]] | None = None,
) -> TradeStatsDict:
    """
    Compute comprehensive statistics from a list of trades.

    This is the SINGLE SOURCE OF TRUTH for all trade statistics.
    Used by backtest results, dashboard, and any other view needing trade stats.

    Breakeven trades (pnl = 0) are counted separately, not as losses.
    Win rate = wins / (wins + losses), excluding breakeven trades.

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
            "breakeven_count": 0,
            "win_rate": 0.0,
            "total_pnl_dollars": 0.0,
            "total_points": 0.0,
            "avg_win_dollars": 0.0,
            "avg_loss_dollars": 0.0,
            "profit_factor": 0.0,
            "exit_breakdown": {},
            "tag_analysis": {},
            "time_of_day_analysis": {},
        }

    # Categorize: wins (pnl > 0), losses (pnl < 0), breakeven (pnl = 0)
    wins = [t for t in trades if float(t.get("pnl_pct") or 0) > 0]
    losses = [t for t in trades if float(t.get("pnl_pct") or 0) < 0]
    breakeven = [t for t in trades if float(t.get("pnl_pct") or 0) == 0]

    total_pnl = sum(float(t.get("pnl_dollars") or 0) for t in trades)
    gross_wins = sum(float(t.get("pnl_dollars") or 0) for t in wins)
    gross_losses = abs(sum(float(t.get("pnl_dollars") or 0) for t in losses))

    # Calculate points as weighted average per contract.
    # For scale-out trades, entry/exit_price only reflects the last exit.
    # Deriving from pnl_dollars accounts for all partial exits correctly.
    def calc_points(t: TradeRow) -> float:
        pnl_dollars = float(t.get("pnl_dollars") or 0)
        ticker = t.get("ticker", "")
        initial_qty = t.get("initial_quantity")
        quantity = initial_qty if initial_qty is not None else t.get("quantity", 1)
        multiplier = get_contract_multiplier(ticker) if ticker else 0
        if not quantity or not multiplier:
            return 0.0
        return pnl_dollars / (multiplier * quantity)

    total_points = sum(calc_points(t) for t in trades)

    # Win rate excludes breakeven trades (only wins vs losses)
    decided_trades = len(wins) + len(losses)
    win_rate = round(100 * len(wins) / decided_trades, 1) if decided_trades > 0 else 0.0

    return {
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven_count": len(breakeven),
        "win_rate": win_rate,
        "total_pnl_dollars": round(total_pnl, 2),
        "total_points": round(total_points, 2),
        "avg_win_dollars": round(gross_wins / len(wins), 2) if wins else 0.0,
        "avg_loss_dollars": round(gross_losses / len(losses), 2) if losses else 0.0,
        "profit_factor": round(gross_wins / gross_losses, 2) if gross_losses > 0 else 0.0,
        "exit_breakdown": compute_exit_breakdown(trades, exits_by_trade),
        "tag_analysis": compute_tag_analysis(trades),
        "time_of_day_analysis": compute_time_of_day_analysis(trades),
    }
