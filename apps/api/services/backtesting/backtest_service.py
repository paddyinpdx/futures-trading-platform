"""
Backtester for Keryx

Runs historical backtests on trading strategies with configurable parameters.
Supports single-day and date-range backtests with trade alert qualification.

===============================================================================
ARCHITECTURAL PRINCIPLE: BACKTESTER IS AN ORCHESTRATOR ONLY
===============================================================================

The backtester MUST NOT contain trade management logic. It is purely an
orchestration layer that:

1. LOADS historical data from the database (alerts, prices, levels, zones)
2. CREATES a HistoricalTimeContext for historical lookups
3. MERGES events (signals + prices) into a chronological timeline
4. REPLAYS events by CALLING THE REAL SERVICES with simulation context
5. COLLECTS results and statistics

The backtester MUST NOT contain:
- Exit condition logic (use TradeMonitoringService)
- Signal qualification logic (use TradeAlertProcessingService)
- Trade opening/closing logic (use TradeManager/TradeExecutionService)
- EMA exit checking (use TradeMonitoringService)
- Breakeven tracking (use TradeMonitoringService)

WHY THIS MATTERS:
On 2026-01-05, a bug was discovered where EMA exits worked for PUT trades but
not CALL trades in backtesting. The root cause was that the backtester had
~500 lines of duplicated trade management logic that diverged from the live
services. The bug existed only in the backtester's copy.

CORRECT PATTERN:
```python
# For each signal in timeline:
result = await alert_service.process_trade_alert(
    alert=signal_data,
    historical_context=context,  # Authority for all timestamps
)
if result.action == "ready_to_trade":
    await trade_manager.open_trade(..., historical_context=context)

# For each price update in timeline:
monitoring_result = await monitoring_service.check_open_trades(
    ticker=ticker,
    current_price=price,
    historical_context=context,  # Authority for all timestamps
)
for exit_decision in monitoring_result.exits:
    await trade_manager.close_trade(..., historical_context=context)
```

All trades are persisted to the database. The services query the database
for open trades and return decisions. The backtester acts on those decisions.

See: plans/backtester-dry-refactoring.md for the full refactoring plan.
===============================================================================
"""

import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from schemas.backtest import BacktestRunConfig

from context import load_time_context

# Backward compatibility alias
load_historical_context = load_time_context
from utils.instruments import get_futures_multiplier, get_instrument_type
from utils.logger import log_debug, log_error, log_info

# Constants for backtest
BACKTEST_ACCOUNT = "Backtest"

# Track cancelled backtest run IDs for graceful cancellation
_cancelled_runs: set[str] = set()

# Track number of active backtests (used to suppress TTS during backtests)
_active_backtest_count: int = 0


def is_backtest_running() -> bool:
    """Check if any backtest is currently running."""
    return _active_backtest_count > 0


def _increment_backtest_count():
    """Increment the active backtest counter."""
    global _active_backtest_count
    _active_backtest_count += 1


def _decrement_backtest_count():
    """Decrement the active backtest counter."""
    global _active_backtest_count
    _active_backtest_count = max(0, _active_backtest_count - 1)


def cancel_backtest(run_id: str) -> bool:
    """
    Mark a backtest run for cancellation.

    Args:
        run_id: The backtest run ID to cancel

    Returns:
        True if cancellation was registered
    """
    _cancelled_runs.add(run_id)
    log_info(f"Backtest run {run_id} marked for cancellation")
    return True


def is_cancelled(run_id: str) -> bool:
    """Check if a backtest run has been cancelled."""
    return run_id in _cancelled_runs


def clear_cancelled(run_id: str) -> None:
    """Remove a run from the cancelled set (cleanup after completion)."""
    _cancelled_runs.discard(run_id)


# NOTE: _cleanup_backtest_data has been removed.
# With backtest run isolation (backtest_run_id on trade_alert_qualifications),
# each run creates its own qualification and trade records. No cleanup needed.
# Previous runs are preserved for historical comparison.
# See: plans/qualification-simplification.md Part D


async def _get_closed_backtest_trades(
    db_pool, backtest_date: date, tz, trade_ticker: str, backtest_run_id: str = None
) -> list:
    """
    Query closed backtest trades for a date from the database.

    Args:
        db_pool: Database connection pool
        backtest_date: Date to query
        tz: Timezone string
        trade_ticker: Ticker for trades (e.g., MES1 for futures)
        backtest_run_id: UUID of the backtest run to filter by (required for isolation)

    Returns:
        List of closed trade dicts
    """
    # Build query with optional backtest_run_id filter
    if backtest_run_id:
        rows = await db_pool.fetch(
            """
            SELECT
                t.*,
                ta.tv_alert_message,
                taq.raw_score as original_confidence,
                taq.qualified_score as qualified_confidence,
                taq.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_qualifications taq ON t.trade_alert_qualification_id = taq.id
            LEFT JOIN trade_alerts ta ON taq.trade_alert_id = ta.id
            WHERE DATE(t.opened_at AT TIME ZONE $1) = $2
              AND t.trading_account = $3
              AND t.ticker = $4
              AND t.status = 'closed'
              AND t.backtest_run_id = $5
            ORDER BY t.opened_at
            """,
            str(tz),
            backtest_date,
            BACKTEST_ACCOUNT,
            trade_ticker,
            backtest_run_id,
        )
    else:
        # Fallback for legacy calls without run_id (shouldn't happen)
        rows = await db_pool.fetch(
            """
            SELECT
                t.*,
                ta.tv_alert_message,
                taq.raw_score as original_confidence,
                taq.qualified_score as qualified_confidence,
                taq.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_qualifications taq ON t.trade_alert_qualification_id = taq.id
            LEFT JOIN trade_alerts ta ON taq.trade_alert_id = ta.id
            WHERE DATE(t.opened_at AT TIME ZONE $1) = $2
              AND t.trading_account = $3
              AND t.ticker = $4
              AND t.status = 'closed'
            ORDER BY t.opened_at
            """,
            str(tz),
            backtest_date,
            BACKTEST_ACCOUNT,
            trade_ticker,
        )

    trades = []
    for row in rows:
        trade = dict(row)
        # Parse qualification details if present
        if trade.get("qualification_details"):
            try:
                details = json.loads(trade["qualification_details"])
                trade["tags"] = details.get("tags", [])
            except (json.JSONDecodeError, TypeError):
                trade["tags"] = []
        else:
            trade["tags"] = []

        # Convert Decimal fields to float for JSON serialization
        for field in [
            "entry_price",
            "exit_price",
            "entry_option_price",
            "exit_option_price",
            "strike",
            "pnl_pct",
            "pnl_dollars",
            "peak_pnl_pct",
            "max_drawdown_pct",
        ]:
            if trade.get(field) is not None:
                trade[field] = float(trade[field])

        # Map DB fields to expected output format
        trade["entry_option"] = trade.get("entry_option_price")
        trade["exit_option"] = trade.get("exit_option_price")
        trade["entry_time"] = trade["opened_at"].isoformat() if trade.get("opened_at") else None
        trade["exit_time"] = trade["closed_at"].isoformat() if trade.get("closed_at") else None

        trades.append(trade)

    return trades


def _extract_confidence_from_message(message: str) -> int | None:
    """Extract confidence from alert message if present."""
    if not message:
        return None
    # Try "(XX%)" format first (e.g., "Pinbar (78%)")
    pct_match = re.search(r"\((\d+)%\)", message)
    if pct_match:
        return int(pct_match.group(1))
    # Try "confidence: XX" format
    conf_match = re.search(r"confidence[:\s]+(\d+)", message.lower())
    if conf_match:
        return int(conf_match.group(1))
    # MAC (MA Cross) alerts have no confidence - they always trade when enabled
    if message.startswith("MAC|"):
        return 100
    return None


def _create_interleaved_timeline(signals: list, prices: list, tz) -> list:
    """
    Create a chronologically sorted timeline of signal and price events.

    This ensures that signals and price updates are processed in the order
    they actually occurred, which is critical for accurate backtesting.

    Args:
        signals: List of signal dicts with 'timestamp' field
        prices: List of (timestamp, price) tuples
        tz: Timezone for localization

    Returns:
        List of (timestamp, event_type, data) tuples sorted by timestamp
        - event_type: 'trade_alert' or 'price'
        - data: trade_alert dict or price float
    """
    timeline = []

    # Add trade alerts to timeline
    for signal in signals:
        ts = signal["timestamp"]
        if ts.tzinfo is None:
            ts = tz.localize(ts)
        timeline.append((ts, "trade_alert", signal))

    # Add prices to timeline
    for ts, price in prices:
        if ts.tzinfo is None:
            ts = tz.localize(ts)
        timeline.append((ts, "price", price))

    # Sort by timestamp
    timeline.sort(key=lambda x: x[0])

    return timeline


def deep_merge(base: dict, override: dict) -> dict:
    """Deep merge two dicts, override takes precedence."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def get_market_holidays(year: int) -> set:
    """
    Get US stock market holidays for a given year.
    Returns a set of date strings in YYYY-MM-DD format.
    """
    from datetime import date, timedelta

    holidays = set()

    # New Year's Day (Jan 1, or observed on Monday if weekend)
    new_year = date(year, 1, 1)
    if new_year.weekday() == 5:  # Saturday
        holidays.add(date(year - 1, 12, 31).isoformat())  # Observed Friday before
    elif new_year.weekday() == 6:  # Sunday
        holidays.add(date(year, 1, 2).isoformat())  # Observed Monday after
    else:
        holidays.add(new_year.isoformat())

    # MLK Day (3rd Monday of January)
    jan_first = date(year, 1, 1)
    first_monday = jan_first + timedelta(days=(7 - jan_first.weekday()) % 7)
    if first_monday.day > 1:
        first_monday = jan_first + timedelta(days=(7 - jan_first.weekday()) % 7)
    mlk_day = first_monday + timedelta(weeks=2)
    holidays.add(mlk_day.isoformat())

    # Presidents Day (3rd Monday of February)
    feb_first = date(year, 2, 1)
    first_monday = feb_first + timedelta(days=(7 - feb_first.weekday()) % 7)
    if feb_first.weekday() == 0:
        first_monday = feb_first
    pres_day = first_monday + timedelta(weeks=2)
    holidays.add(pres_day.isoformat())

    # Good Friday (varies - 2 days before Easter Sunday)
    # Easter calculation using anonymous Gregorian algorithm
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    easter = date(year, month, day)
    good_friday = easter - timedelta(days=2)
    holidays.add(good_friday.isoformat())

    # Memorial Day (last Monday of May)
    may_last = date(year, 5, 31)
    memorial_day = may_last - timedelta(days=(may_last.weekday() - 0) % 7)
    holidays.add(memorial_day.isoformat())

    # Juneteenth (June 19, or observed)
    juneteenth = date(year, 6, 19)
    if juneteenth.weekday() == 5:  # Saturday
        holidays.add(date(year, 6, 18).isoformat())
    elif juneteenth.weekday() == 6:  # Sunday
        holidays.add(date(year, 6, 20).isoformat())
    else:
        holidays.add(juneteenth.isoformat())

    # Independence Day (July 4, or observed)
    july_4 = date(year, 7, 4)
    if july_4.weekday() == 5:  # Saturday
        holidays.add(date(year, 7, 3).isoformat())
    elif july_4.weekday() == 6:  # Sunday
        holidays.add(date(year, 7, 5).isoformat())
    else:
        holidays.add(july_4.isoformat())

    # Labor Day (1st Monday of September)
    sep_first = date(year, 9, 1)
    labor_day = sep_first + timedelta(days=(7 - sep_first.weekday()) % 7)
    if sep_first.weekday() == 0:
        labor_day = sep_first
    holidays.add(labor_day.isoformat())

    # Thanksgiving (4th Thursday of November)
    nov_first = date(year, 11, 1)
    first_thursday = nov_first + timedelta(days=(3 - nov_first.weekday()) % 7)
    if nov_first.weekday() <= 3:
        first_thursday = nov_first + timedelta(days=(3 - nov_first.weekday()))
    else:
        first_thursday = nov_first + timedelta(days=(7 - nov_first.weekday() + 3))
    thanksgiving = first_thursday + timedelta(weeks=3)
    holidays.add(thanksgiving.isoformat())

    # Christmas (Dec 25, or observed)
    christmas = date(year, 12, 25)
    if christmas.weekday() == 5:  # Saturday
        holidays.add(date(year, 12, 24).isoformat())
    elif christmas.weekday() == 6:  # Sunday
        holidays.add(date(year, 12, 26).isoformat())
    else:
        holidays.add(christmas.isoformat())

    return holidays


async def get_available_dates(db_pool, tz, days: int = 730) -> dict:
    """
    Get all weekdays available for backtesting.
    Returns all weekdays (excluding holidays) in the lookback period.
    Data availability is checked separately via preflight endpoint.
    """
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    # Generate all weekdays in the range (use provided timezone)
    today = datetime.now(ZoneInfo(str(tz))).date()
    start_date = today - timedelta(days=days)

    # Get holidays for relevant years
    years_to_check = set()
    current = start_date
    while current <= today:
        years_to_check.add(current.year)
        current += timedelta(days=365)
    years_to_check.add(today.year)

    holidays = set()
    for year in years_to_check:
        holidays |= get_market_holidays(year)

    # Generate all weekdays excluding holidays
    available = []
    current = today
    while current >= start_date:
        # Monday=0, Sunday=6 - exclude Saturday(5) and Sunday(6)
        if current.weekday() < 5 and current.isoformat() not in holidays:
            available.append({"date": current.isoformat()})
        current -= timedelta(days=1)

    return {"available_dates": available}


async def run_date_range(
    dates_to_test: list, params: dict, db_pool, trading_engine, config: dict
) -> dict:
    """Run backtests for multiple dates and aggregate results."""
    all_trades = []
    all_skipped = []
    daily_results = []
    aggregated_alerts_by_source: dict[str, int] = {}

    for test_date in dates_to_test:
        single_date_params = {**params, "date": test_date.isoformat()}
        single_date_params.pop("date_range", None)

        result = await run_single_day(single_date_params, db_pool, trading_engine, config)

        if "error" in result:
            continue

        if "total_pnl_dollars" not in result or "trades" not in result:
            continue

        all_trades.extend(result.get("trades_detail", []))
        all_skipped.extend(result.get("skipped_alerts", []))

        # Aggregate alerts_by_source from each day
        for source, count in result.get("alerts_by_source", {}).items():
            aggregated_alerts_by_source[source] = aggregated_alerts_by_source.get(source, 0) + count

        daily_results.append(
            {
                "date": test_date.isoformat(),
                "trades": result["total_trades"],
                "wins": result.get("wins", 0),
                "losses": result.get("losses", 0),
                "pnl_dollars": result["total_pnl_dollars"],
            }
        )

    if not all_trades:
        return {"error": "No trades found in date range"}

    wins = [t for t in all_trades if t["pnl_pct"] > 0]
    losses = [t for t in all_trades if t["pnl_pct"] < 0]
    total_pnl = sum(t["pnl_dollars"] for t in all_trades)
    profit_factor = (
        (sum(t["pnl_dollars"] for t in wins) / abs(sum(t["pnl_dollars"] for t in losses)))
        if losses
        else 0
    )

    time_analysis = defaultdict(lambda: {"count": 0, "wins": 0, "total_pnl": 0})

    for trade in all_trades:
        entry_time = datetime.fromisoformat(trade["entry_time"])
        hour = entry_time.strftime("%H:00")

        time_analysis[hour]["count"] += 1
        if trade["pnl_pct"] > 0:
            time_analysis[hour]["wins"] += 1
        time_analysis[hour]["total_pnl"] += trade["pnl_dollars"]

    time_of_day_analysis = {}
    for hour, stats in time_analysis.items():
        time_of_day_analysis[hour] = {
            "count": stats["count"],
            "wins": stats["wins"],
            "win_rate": round(100 * stats["wins"] / stats["count"]) if stats["count"] > 0 else 0,
            "total_pnl": round(stats["total_pnl"]),
            "avg_pnl": round(stats["total_pnl"] / stats["count"]) if stats["count"] > 0 else 0,
        }

    tag_stats = {}
    for trade in all_trades:
        for tag in trade.get("tags", []):
            if tag not in tag_stats:
                tag_stats[tag] = {"count": 0, "wins": 0, "total_pnl": 0}
            tag_stats[tag]["count"] += 1
            if trade["pnl_pct"] > 0:
                tag_stats[tag]["wins"] += 1
            tag_stats[tag]["total_pnl"] += trade["pnl_dollars"]

    return {
        "date_range": {
            "start": dates_to_test[0].isoformat(),
            "end": dates_to_test[-1].isoformat(),
            "days": len(dates_to_test),
        },
        "params": params,
        "alerts_processed": len(all_trades) + len(all_skipped),
        "alerts_by_source": aggregated_alerts_by_source,
        "alerts_skipped": len(all_skipped),
        "total_trades": len(all_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100 * len(wins) / len(all_trades)) if all_trades else 0,
        "total_pnl_dollars": round(total_pnl),
        "avg_win_dollars": round(sum(t["pnl_dollars"] for t in wins) / len(wins)) if wins else 0,
        "avg_loss_dollars": round(sum(t["pnl_dollars"] for t in losses) / len(losses))
        if losses
        else 0,
        "profit_factor": round(profit_factor, 2),
        "max_drawdown_pct": min((t.get("max_drawdown_pct", 0) for t in all_trades), default=0),
        "tag_analysis": tag_stats,
        "time_of_day_analysis": time_of_day_analysis,
        "daily_results": daily_results,
        "trades_detail": all_trades[:100],
        "skipped_alerts": all_skipped[:50],
    }


async def run_backtest(
    run_config: "BacktestRunConfig", db_pool, trading_engine, config: dict
) -> dict:
    """
    Run a backtest with validated configuration.

    This is the primary entry point for backtests. The BacktestRunConfig model
    contains all required parameters - no fallbacks are applied.

    Args:
        run_config: Validated backtest configuration from router
        db_pool: Database connection pool
        trading_engine: Trading engine instance
        config: Global system config

    Returns:
        Dict with backtest results including trades, win_rate, total_pnl, etc.
    """

    # Track active backtest to suppress TTS announcements
    _increment_backtest_count()
    try:
        return await _run_backtest_impl(run_config, db_pool, trading_engine, config)
    finally:
        _decrement_backtest_count()


async def _run_backtest_impl(
    run_config: "BacktestRunConfig", db_pool, trading_engine, config: dict
) -> dict:
    """Internal implementation of run_backtest."""

    # Handle date range vs single day
    if run_config.date_start != run_config.date_end:
        # Multi-day backtest
        dates_to_test = []
        current = run_config.date_start
        while current <= run_config.date_end:
            dates_to_test.append(current)
            current += timedelta(days=1)

        # Convert to legacy params format for run_date_range
        # TODO: Refactor run_date_range to use BacktestRunConfig directly
        params = _config_to_params(run_config)
        return await run_date_range(dates_to_test, params, db_pool, trading_engine, config)

    # Single day backtest - convert config to params for now
    # TODO: Refactor _run_single_day_impl to use BacktestRunConfig directly
    params = _config_to_params(run_config)
    return await _run_single_day_impl(params, db_pool, trading_engine, config)


def _config_to_params(run_config: "BacktestRunConfig") -> dict:
    """Convert BacktestRunConfig to legacy params dict.

    This is a temporary bridge until _run_single_day_impl is refactored
    to use BacktestRunConfig directly.
    """
    params = {
        "date": run_config.date_start.isoformat(),
        "ticker": run_config.position.ticker,
        "quantity": run_config.position.quantity,
        "position_config": {
            "ticker": run_config.position.ticker,
            "quantity": run_config.position.quantity,
        },
        "trade_alert_qualification": run_config.qualification,
        "profit_target_pct": run_config.management.profit_target_pct,
        "stop_loss_pct": run_config.management.stop_loss_pct,
        "max_open_trades": run_config.management.max_open_trades,
        "breakeven": run_config.management.breakeven,
        "trailing": run_config.management.trailing,
        "exit_on_loss_of_ema": run_config.management.exit_on_loss_of_ema,
        "eod_risk_close": run_config.management.eod_risk_close,
    }

    if run_config.backtest_run_id:
        params["backtest_run_id"] = str(run_config.backtest_run_id)

    # For multi-day, also include date_range
    if run_config.date_start != run_config.date_end:
        params["date_range"] = {
            "start": run_config.date_start.isoformat(),
            "end": run_config.date_end.isoformat(),
        }

    return params


async def run_single_day(params: dict, db_pool, trading_engine, config: dict) -> dict:
    """
    DEPRECATED: Use run_backtest() with BacktestRunConfig instead.

    Backtest a single day with alternate trading/trade_alert_qualification parameters.
    """
    # Track active backtest to suppress TTS announcements
    _increment_backtest_count()
    try:
        return await _run_single_day_impl(params, db_pool, trading_engine, config)
    finally:
        _decrement_backtest_count()


async def _run_single_day_impl(params: dict, db_pool, trading_engine, config: dict) -> dict:
    """Internal implementation of run_single_day."""
    # Check if date range or single date
    date_range_param = params.get("date_range")
    if date_range_param:
        start_str = date_range_param.get("start")
        end_str = date_range_param.get("end")

        try:
            start_date = date.fromisoformat(start_str)
            end_date = date.fromisoformat(end_str)
        except (ValueError, AttributeError):
            return {"error": "Invalid date range format"}

        dates_to_test = []
        current = start_date
        while current <= end_date:
            dates_to_test.append(current)
            current += timedelta(days=1)

        return await run_date_range(dates_to_test, params, db_pool, trading_engine, config)

    date_str = params.get("date", date.today().isoformat())
    try:
        backtest_date = date.fromisoformat(date_str)
    except ValueError:
        return {"error": f"Invalid date format: {date_str}"}

    # Build trade alert qualifier config with overrides
    base_qualifier_config = config.get("trade_alert_qualification", {})
    qualifier_override = params.get("trade_alert_qualification", {})
    qualifier_config = deep_merge(base_qualifier_config, qualifier_override)

    # Build trading config from params or config (no more modes)
    profit_target = params.get("profit_target_pct", config.get("profit_target_pct", 50))
    stop_loss = params.get("stop_loss_pct", config.get("stop_loss_pct", 30))
    max_open = params.get("max_open_trades", config.get("max_open_trades", 10))

    if "profit_target_pct" not in qualifier_override:
        qualifier_config["profit_target_pct"] = profit_target if profit_target is not None else 500
    if "stop_loss_pct" not in qualifier_override:
        qualifier_config["stop_loss_pct"] = stop_loss if stop_loss is not None else 30

    log_info(
        f"Backtest profit_target={qualifier_config.get('profit_target_pct')}%, stop_loss={qualifier_config.get('stop_loss_pct')}%"
    )

    be_config_base = config.get("breakeven", {})
    be_config = params.get("breakeven", be_config_base)
    be_enabled = be_config.get("enabled", False)

    trail_config_base = config.get("trailing", {})
    trail_config = params.get("trailing", trail_config_base)

    ema_exit_config = config.get("exit_on_loss_of_ema", {})

    # EOD risk close config is now handled by TradeMonitoringService
    # These variables are no longer needed in the backtester

    tz = trading_engine.tz

    # =======================================================================
    # INSTRUMENT MAPPING: Determine signal source and trade ticker
    # Allows trading MES1 futures using SPX signals (same family)
    # =======================================================================
    trade_ticker = params.get("ticker", "SPX")
    # Derive instrument_type from ticker - TradeManager handles this internally,
    # but we need it here for logging and futures multiplier validation
    instrument_type = get_instrument_type(trade_ticker)

    # For futures, get the contract multiplier
    futures_multiplier = None
    if instrument_type == "future":
        futures_multiplier = get_futures_multiplier(trade_ticker)
        if futures_multiplier is None:
            return {"error": f"{trade_ticker} is not a recognized futures ticker"}

    log_info(
        f"Backtest: trading {trade_ticker} ({instrument_type})"
        + (f" [multiplier: ${futures_multiplier}/pt]" if futures_multiplier else "")
    )

    # Load trade alerts from database
    # Trade alerts must come from the same ticker as position.ticker
    raw_signals = await db_pool.fetch(
        """
        SELECT a.id, a.ticker, a.direction, a.price,
               a.source, a.tv_alert_message, a.created_at as timestamp,
               c.raw_score as stored_confidence
        FROM trade_alerts a
        LEFT JOIN trade_alert_qualifications c ON c.trade_alert_id = a.id AND c.backtest_run_id IS NULL
        WHERE a.ticker = $1
          AND DATE(a.created_at AT TIME ZONE $2) = $3
          AND a.direction IS NOT NULL
        ORDER BY a.created_at
        """,
        trade_ticker,
        str(tz),
        backtest_date,
    )

    # Convert to dicts and extract confidence from message if not stored
    signals = []
    for row in raw_signals:
        signal = dict(row)
        # Use stored confidence if available, otherwise parse from message
        if signal.get("stored_confidence") is not None:
            signal["confidence"] = signal["stored_confidence"]
        else:
            parsed_conf = _extract_confidence_from_message(signal.get("tv_alert_message"))
            signal["confidence"] = parsed_conf if parsed_conf else 50
        signals.append(signal)

    # =======================================================================
    # LOAD SIMULATION CONTEXT
    # Uses HistoricalTimeContext for time-aware historical data lookups.
    # All data (prices, levels, zones) comes from the same ticker (position.ticker).
    # The DA checker handles backfilling from ThetaData if data is missing.
    # =======================================================================
    historical_context = await load_historical_context(
        db_pool,
        backtest_date,
        ticker=trade_ticker,
        tz=tz,
    )

    if not historical_context.prices:
        return {"error": f"No price data for {trade_ticker} on {date_str}"}

    # Price timeline for interleaved processing
    price_timeline = historical_context.prices  # List of (timestamp, price) tuples

    # =======================================================================
    # NOTE: Option pricing is now handled by TradeManager/TradeMonitoringService
    # The backtester no longer needs direct access to option pricing functions.
    # Trade entry pricing: handled by TradeManager.open_trade()
    # Trade exit pricing: handled by TradeMonitoringService.check_open_trades()
    # =======================================================================

    # =======================================================================
    # NOTE: Cleanup removed - with backtest run isolation (backtest_run_id),
    # each run creates its own qualification and trade records. Previous runs
    # are preserved for historical comparison.
    # =======================================================================

    # Simulation state (trades are now in DB, not in-memory)
    trade_log = []
    skipped_alerts = []
    qualification_results = []

    # =======================================================================
    # CREATE INTERLEAVED TIMELINE
    # Merges signals and prices into chronological order so exits are checked
    # BEFORE new signals are processed. This is critical because:
    # - Price updates may trigger EMA exits
    # - If we process all signals first, trades hit max_open and signals are skipped
    # - But if prices are interleaved, EMA exits free up slots for new trades
    # =======================================================================
    timeline = _create_interleaved_timeline(signals, price_timeline, tz)
    log_debug(f"Created interleaved timeline with {len(timeline)} events")

    # Track which signals have been processed (to avoid duplicate processing)
    processed_signal_ids = set()

    # =======================================================================
    # PROCESS INTERLEAVED TIMELINE
    # For each event (signal or price), process in chronological order
    # =======================================================================
    backtest_run_id = params.get("backtest_run_id")
    cancelled = False

    for event_ts, event_type, event_data in timeline:
        # Check for cancellation at start of each iteration
        if backtest_run_id and is_cancelled(backtest_run_id):
            log_info(f"Backtest {backtest_run_id} cancelled by user")
            cancelled = True
            break

        ts_tz = event_ts.astimezone(tz) if event_ts.tzinfo else tz.localize(event_ts)
        current_time = ts_tz.time()

        # Skip events outside market hours
        if current_time < trading_engine.market_open:
            continue

        # ===================================================================
        # PRICE EVENT: Check exits via TradeManager (per architectural principle)
        # The backtester ONLY orchestrates - all trade logic is in TradeMonitoringService
        # ===================================================================
        if event_type == "price":
            price = event_data
            historical_context.current_time = ts_tz

            # Delegate ALL trade monitoring to TradeManager -> TradeMonitoringService
            # This handles: stop/target, breakeven, trailing, EMA exit, EOD risk, settlement
            closed_trades = await trading_engine.check_open_trades(
                trade_ticker,
                price,
                historical_context=historical_context,
                account_name=BACKTEST_ACCOUNT,
            )

            # Log any closed trades
            for closed_trade in closed_trades:
                exit_reason = closed_trade.get("exit_reason", "unknown")
                pnl_pct = float(closed_trade.get("pnl_pct") or 0)
                # Handle both options (with strike) and futures (no strike)
                opt_type = closed_trade.get("option_type")
                strike = closed_trade.get("strike")
                if opt_type and strike:
                    trade_log.append(
                        f"{ts_tz.strftime('%H:%M')} CLOSE {opt_type.upper()} {strike} - {exit_reason} ({pnl_pct:+.0f}%)"
                    )
                else:
                    direction = closed_trade.get("direction", "").upper()
                    trade_log.append(
                        f"{ts_tz.strftime('%H:%M')} CLOSE {direction} - {exit_reason} ({pnl_pct:+.0f}%)"
                    )

            continue  # Done with price event

        # ===================================================================
        # TRADE ALERT EVENT: Process trade alert
        # ===================================================================
        signal = event_data
        signal_id = signal.get("id")

        # Skip if already processed (shouldn't happen with interleaved timeline, but safety check)
        if signal_id and signal_id in processed_signal_ids:
            continue
        if signal_id:
            processed_signal_ids.add(signal_id)

        signal_time = ts_tz
        direction = signal["direction"]
        price = (
            float(signal["price"])
            if signal["price"]
            else historical_context.get_price_at(signal_time)
        )

        if not price:
            continue

        if current_time >= trading_engine.market_close:
            continue

        # ===================================================================
        # PROCESS TRADE ALERT VIA TRADEMANAGER (per architectural principle)
        # TradeManager handles ALL qualification logic internally. The backtester
        # treats it as a black box and only acts on the returned decision.
        # ===================================================================
        historical_context.current_time = signal_time
        alert_id = signal.get("id")
        raw_confidence = signal["confidence"] or 50

        # Build alert dict for process_trade_alert
        # Trade alerts come from the same ticker as position.ticker
        # NOTE: instrument_type is NOT passed here - TradeManager derives it from ticker
        alert_for_processing = {
            "ticker": trade_ticker,
            "direction": direction,
            "price": price,
            "confidence": raw_confidence,
            "timestamp": signal_time.isoformat(),
        }

        # Call TradeManager.process_trade_alert() - this handles:
        # - Storing confidence records
        # - Running full qualification pipeline (including market conditions)
        # - Checking trading rules (market hours, max trades, min confidence)
        process_result = await trading_engine.process_trade_alert(
            alert=alert_for_processing,
            historical_context=historical_context,
            require_approval=False,
            account_name=BACKTEST_ACCOUNT,
            backtest_run_id=params.get("backtest_run_id"),
            existing_alert_id=str(alert_id) if alert_id else None,
        )

        # Extract qualification info from result
        qualified_confidence = process_result.get("qualified_confidence", raw_confidence)
        qualification_tags = process_result.get("qualification_tags", [])
        qualification_info = process_result.get("qualification", {})
        action = process_result.get("action", "skip")
        reason = process_result.get("reason")
        original_confidence = qualification_info.get("original_confidence", raw_confidence)

        # Record qualification result for analysis
        qualification_results.append(
            {
                "signal_id": alert_id,
                "direction": direction,
                "raw_confidence": raw_confidence,
                "qualified_confidence": qualified_confidence,
                "tags": qualification_tags,
                "qualification_trace": qualification_info.get("qualification_trace"),
                "levels": historical_context.get_levels_at(signal_time, trade_ticker),
            }
        )

        # Handle skip actions (qualification hard rejections, min confidence, etc.)
        if action == "skip":
            skipped_alerts.append(
                {
                    "time": signal_time.isoformat(),
                    "direction": direction,
                    "original_confidence": original_confidence,
                    "qualified_confidence": qualified_confidence,
                    "reason": reason,
                    "tags": qualification_tags,
                }
            )
            trade_log.append(
                f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - {reason} "
                f"(conf: {original_confidence} -> {qualified_confidence})"
            )
            continue

        # ===================================================================
        # TRADE/PENDING CREATED BY TRADEMANAGER
        # process_trade_alert handles everything: qualification, restrictions,
        # and opening trades or creating pending orders. We just log the result.
        # The backtester is DUMB - it only checks if a trade was created.
        # ===================================================================
        option_type = "call" if direction == "bullish" else "put"
        trade_data = process_result.get("trade")

        if trade_data:
            # A trade was created (open or pending) - log based on trade status
            status = trade_data.get("status", "open")
            if status == "pending":
                limit_price = float(trade_data.get("limit_price", 0))
                trade_log.append(
                    f"{signal_time.strftime('%H:%M')} PENDING {direction.upper()} @ ${limit_price:.2f} "
                    f"(conf: {original_confidence} -> {qualified_confidence})"
                )
            else:
                # Handle both options (with strike) and futures (no strike)
                strike = trade_data.get("strike")
                entry_price = trade_data.get("entry_option_price") or trade_data.get(
                    "entry_price", 0
                )
                entry_price = float(entry_price) if entry_price else 0
                if strike:
                    trade_log.append(
                        f"{signal_time.strftime('%H:%M')} OPEN {option_type.upper()} {strike} @ ${entry_price:.2f} "
                        f"(conf: {original_confidence} -> {qualified_confidence}, tags: {qualification_tags})"
                    )
                else:
                    # Futures - no strike, just direction and entry price
                    trade_log.append(
                        f"{signal_time.strftime('%H:%M')} OPEN {direction.upper()} @ ${entry_price:.2f} "
                        f"(conf: {original_confidence} -> {qualified_confidence}, tags: {qualification_tags})"
                    )
        else:
            # No trade created but not a skip - log for debugging
            log_error(f"No trade created but action was not skip: {action}")
            trade_log.append(
                f"{signal_time.strftime('%H:%M')} NO_TRADE {direction.upper()} - action: {action}"
            )

    # =======================================================================
    # FORCE SETTLEMENT: Close any remaining open trades at market close
    # This handles the case where no price events occurred at/after market close
    # EXCEPTION: If backtesting TODAY during market hours, leave trades open
    # so they can be managed as live positions going forward
    # =======================================================================
    remaining_open = await trading_engine.get_open_trades(
        ticker=trade_ticker, account_name=BACKTEST_ACCOUNT
    )
    if remaining_open:
        # Check if we're backtesting today and market is still open
        now = datetime.now(tz)
        is_today = backtest_date == now.date()
        market_still_open = now.time() < trading_engine.market_close

        if is_today and market_still_open:
            # Don't force settlement - leave trades open for live management
            log_info(
                f"Backtesting today during market hours - leaving {len(remaining_open)} "
                f"trades open for live management"
            )
        else:
            # Normal settlement logic for historical backtests or after market close
            settlement_time = tz.localize(
                datetime.combine(backtest_date, trading_engine.market_close)
            )
            historical_context.current_time = settlement_time

            # Get last price from the timeline (or use 0 if none)
            last_price = price_timeline[-1][1] if price_timeline else 0

            log_info(
                f"Forcing settlement of {len(remaining_open)} open trades at market close "
                f"(price={last_price})"
            )

            # Call check_open_trades - monitoring service will detect settlement time
            settled_trades = await trading_engine.check_open_trades(
                trade_ticker,
                last_price,
                historical_context=historical_context,
                account_name=BACKTEST_ACCOUNT,
            )

            for trade in settled_trades:
                pnl_pct = float(trade.get("pnl_pct") or 0)
                opt_type = trade.get("option_type")
                strike = trade.get("strike")
                if opt_type and strike:
                    trade_log.append(
                        f"{settlement_time.strftime('%H:%M')} SETTLE {opt_type.upper()} {strike} ({pnl_pct:+.0f}%)"
                    )
                else:
                    direction = trade.get("direction", "").upper()
                    trade_log.append(
                        f"{settlement_time.strftime('%H:%M')} SETTLE {direction} ({pnl_pct:+.0f}%)"
                    )

    # =======================================================================
    # HANDLE CANCELLATION
    # If cancelled, clean up and return early with partial results
    # =======================================================================
    if cancelled:
        clear_cancelled(backtest_run_id)
        return {
            "date": date_str,
            "cancelled": True,
            "message": "Backtest cancelled by user",
            "trade_log": trade_log,
        }

    # Clean up cancellation tracking
    if backtest_run_id:
        clear_cancelled(backtest_run_id)

    # =======================================================================
    # CALCULATE STATS FROM DATABASE
    # Trades are now created and closed via TradeManager, query DB for results
    # =======================================================================
    closed_trades = await _get_closed_backtest_trades(
        db_pool, backtest_date, tz, trade_ticker, backtest_run_id
    )

    if not closed_trades:
        # Count alerts by source even when no trades
        alerts_by_source: dict[str, int] = {}
        for sig in signals:
            source = sig.get("source", "unknown")
            alerts_by_source[source] = alerts_by_source.get(source, 0) + 1

        return {
            "date": date_str,
            "params": params,
            "alerts_processed": len(signals),
            "alerts_by_source": alerts_by_source,
            "alerts_skipped": len(skipped_alerts),
            "total_trades": 0,
            "message": "No trades generated",
            "skipped_alerts": skipped_alerts[:20],
            "trade_log": trade_log,
        }

    wins = [t for t in closed_trades if t["pnl_pct"] > 0]
    losses = [t for t in closed_trades if t["pnl_pct"] <= 0]
    total_pnl = sum(t["pnl_dollars"] for t in closed_trades)

    gross_wins = sum(t["pnl_pct"] for t in wins) if wins else 0
    gross_losses = abs(sum(t["pnl_pct"] for t in losses)) if losses else 0

    if gross_losses > 0:
        profit_factor = round(gross_wins / gross_losses, 2)
    else:
        profit_factor = 999.99

    max_drawdown = min(t.get("max_drawdown_pct", 0) for t in closed_trades)

    tag_stats = {}
    for trade in closed_trades:
        for tag in trade.get("tags", []):
            if tag not in tag_stats:
                tag_stats[tag] = {"count": 0, "wins": 0, "total_pnl": 0}
            tag_stats[tag]["count"] += 1
            if trade["pnl_pct"] > 0:
                tag_stats[tag]["wins"] += 1
            tag_stats[tag]["total_pnl"] += trade["pnl_dollars"]

    # Count alerts by source
    alerts_by_source: dict[str, int] = {}
    for sig in signals:
        source = sig.get("source", "unknown")
        alerts_by_source[source] = alerts_by_source.get(source, 0) + 1

    return {
        "date": date_str,
        "params": {
            "trade_alert_qualification": qualifier_config,
            "profit_target_pct": profit_target,
            "stop_loss_pct": stop_loss,
            "max_open_trades": max_open,
            "breakeven": be_config if be_enabled else None,
            "trailing": trail_config if trail_config.get("enabled") else None,
            "exit_on_loss_of_ema": ema_exit_config if ema_exit_config else None,
            "eod_risk_close": params.get("eod_risk_close", config.get("eod_risk_close", {})),
        },
        "alerts_processed": len(signals),
        "alerts_by_source": alerts_by_source,
        "alerts_skipped": len(skipped_alerts),
        "total_trades": len(closed_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100 * len(wins) / len(closed_trades)),
        "total_pnl_dollars": round(total_pnl),
        "avg_win_dollars": round(sum(t["pnl_dollars"] for t in wins) / len(wins)) if wins else 0,
        "avg_loss_dollars": round(sum(t["pnl_dollars"] for t in losses) / len(losses))
        if losses
        else 0,
        "profit_factor": profit_factor,
        "max_drawdown_pct": round(max_drawdown),
        "tag_analysis": tag_stats,
        "trade_log": trade_log,
        "trades_detail": closed_trades,
        "skipped_alerts": skipped_alerts[:20],
    }


# NOTE: _persist_confidences and _persist_trades functions removed
# Trades and confidences are now created via TradeManager during replay
# This ensures proper linkage with alerts (mark_alert_traded) and consistent data
