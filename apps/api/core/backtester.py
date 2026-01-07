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

import csv
import io
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

import pytz

from core.pnl_calculator import calculate_pnl
from core.simulation_context import load_historical_context
from core.trade_alert_qualifier import TradeAlertQualifier
from utils.logger import log_debug, log_error, log_info

# Constants for backtest
BACKTEST_ACCOUNT = "Backtest"


async def _cleanup_backtest_data(db_pool, backtest_date: date, tz) -> dict:
    """
    Delete existing backtest data for a date before running a new backtest.

    This ensures clean state and prevents conflicts with previous backtest runs.
    Cleans up: trades, confidences, and resets alert 'traded' flags.

    Args:
        db_pool: Database connection pool
        backtest_date: Date to clean up
        tz: Timezone string

    Returns:
        Dict with counts of deleted/reset records
    """
    deleted = {"trades": 0, "confidences": 0, "alerts_reset": 0}

    # Delete Backtest trades that either:
    # 1. Have opened_at on the backtest date, OR
    # 2. Link to alerts on the backtest date (handles old trades with wrong opened_at)
    result = await db_pool.execute(
        """
        DELETE FROM trades
        WHERE schwab_account = $3
          AND ticker = 'SPX'
          AND (
              DATE(opened_at AT TIME ZONE $1) = $2
              OR trade_alert_confidence_id IN (
                  SELECT c.id FROM trade_alert_confidences c
                  JOIN trade_alerts a ON c.alert_id = a.id
                  WHERE DATE(a.created_at AT TIME ZONE $1) = $2
                    AND a.ticker = 'SPX'
              )
          )
        """,
        str(tz),
        backtest_date,
        BACKTEST_ACCOUNT,
    )
    deleted["trades"] = int(result.split()[-1]) if result else 0

    # Delete confidences that are ONLY linked to Backtest trades (or no trades at all)
    # Don't delete confidences linked to live/other account trades
    result = await db_pool.execute(
        """
        DELETE FROM trade_alert_confidences
        WHERE alert_id IN (
            SELECT id FROM trade_alerts
            WHERE DATE(created_at AT TIME ZONE $1) = $2
              AND ticker = 'SPX'
        )
        AND NOT EXISTS (
            SELECT 1 FROM trades t
            WHERE t.trade_alert_confidence_id = trade_alert_confidences.id
              AND t.schwab_account != $3
        )
        """,
        str(tz),
        backtest_date,
        BACKTEST_ACCOUNT,
    )
    deleted["confidences"] = int(result.split()[-1]) if result else 0

    # Reset 'traded' flag on alerts that don't have non-Backtest trades
    # (alerts with live trades should stay marked as traded)
    result = await db_pool.execute(
        """
        UPDATE trade_alerts
        SET traded = FALSE
        WHERE DATE(created_at AT TIME ZONE $1) = $2
          AND ticker = 'SPX'
          AND traded = TRUE
          AND NOT EXISTS (
              SELECT 1 FROM trade_alert_confidences c
              JOIN trades t ON t.trade_alert_confidence_id = c.id
              WHERE c.alert_id = trade_alerts.id
                AND t.schwab_account != $3
          )
        """,
        str(tz),
        backtest_date,
        BACKTEST_ACCOUNT,
    )
    deleted["alerts_reset"] = int(result.split()[-1]) if result else 0

    log_debug(
        f"Cleaned up backtest data for {backtest_date}: {deleted['trades']} trades, "
        f"{deleted['confidences']} confidences, {deleted['alerts_reset']} alerts reset"
    )

    return deleted


async def _get_closed_backtest_trades(db_pool, backtest_date: date, tz) -> list:
    """
    Query closed backtest trades for a date from the database.

    Args:
        db_pool: Database connection pool
        backtest_date: Date to query
        tz: Timezone string

    Returns:
        List of closed trade dicts
    """
    rows = await db_pool.fetch(
        """
        SELECT
            t.*,
            ta.tv_alert_message,
            tac.raw_score as original_confidence,
            tac.qualified_score as qualified_confidence,
            tac.qualification_details
        FROM trades t
        LEFT JOIN trade_alert_confidences tac ON t.trade_alert_confidence_id = tac.id
        LEFT JOIN trade_alerts ta ON tac.alert_id = ta.id
        WHERE DATE(t.opened_at AT TIME ZONE $1) = $2
          AND t.schwab_account = $3
          AND t.ticker = 'SPX'
          AND t.status = 'closed'
        ORDER BY t.opened_at
        """,
        str(tz),
        backtest_date,
        BACKTEST_ACCOUNT,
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
            "option_pnl_pct",
            "option_pnl_dollars",
            "peak_pnl_pct",
            "max_drawdown_pct",
        ]:
            if trade.get(field) is not None:
                trade[field] = float(trade[field])

        # Map DB fields to expected output format
        trade["entry_option"] = trade.get("entry_option_price")
        trade["exit_option"] = trade.get("exit_option_price")
        trade["pnl_pct"] = trade.get("option_pnl_pct", 0)
        trade["pnl_dollars"] = trade.get("option_pnl_dollars", 0)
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
        - event_type: 'signal' or 'price'
        - data: signal dict or price float
    """
    timeline = []

    # Add signals to timeline
    for signal in signals:
        ts = signal["timestamp"]
        if ts.tzinfo is None:
            ts = tz.localize(ts)
        timeline.append((ts, "signal", signal))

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


async def get_available_dates(db_pool, tz, days: int = 60) -> dict:
    """
    Get dates that have sufficient data for backtesting.
    Returns dates with both price snapshots and trade alerts.
    Excludes weekends and market holidays.
    """
    dates = await db_pool.fetch(
        """
        SELECT
            DATE(p.created_at AT TIME ZONE $1) as date,
            COUNT(DISTINCT a.id) as signal_count,
            COUNT(DISTINCT p.created_at) as price_count
        FROM underlying_prices p
        LEFT JOIN trade_alerts a
            ON DATE(p.created_at AT TIME ZONE $1) = DATE(a.created_at AT TIME ZONE $1)
            AND a.ticker = 'SPX'
        WHERE p.ticker = 'SPX'
            AND p.created_at >= NOW() - INTERVAL '1 day' * $2
            -- Exclude weekends (0 = Sunday, 6 = Saturday)
            AND EXTRACT(dow FROM DATE(p.created_at AT TIME ZONE $1)) NOT IN (0, 6)
        GROUP BY DATE(p.created_at AT TIME ZONE $1)
        HAVING COUNT(DISTINCT p.created_at) >= 10
            AND COUNT(DISTINCT a.id) >= 1
        ORDER BY date DESC
    """,
        str(tz),
        days,
    )

    # Get holidays for relevant years
    from datetime import datetime

    current_year = datetime.now().year
    holidays = get_market_holidays(current_year) | get_market_holidays(current_year - 1)

    return {
        "available_dates": [
            {
                "date": row["date"].isoformat(),
                "signal_count": row["signal_count"],
                "price_snapshots": row["price_count"],
            }
            for row in dates
            if row["date"].isoformat() not in holidays
        ]
    }


async def run_date_range(
    dates_to_test: list, params: dict, db_pool, trading_engine, config: dict
) -> dict:
    """Run backtests for multiple dates and aggregate results."""
    all_trades = []
    all_skipped = []
    daily_results = []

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

        daily_results.append(
            {
                "date": test_date.isoformat(),
                "trades": result["trades"],
                "pnl": result["total_pnl_dollars"],
                "win_rate": result["win_rate"],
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
        "alerts_found": len(all_trades) + len(all_skipped),
        "alerts_skipped": len(all_skipped),
        "trades": len(all_trades),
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


async def run_single_day(params: dict, db_pool, trading_engine, config: dict) -> dict:
    """
    Backtest a single day with alternate trading/trade_alert_qualification parameters.

    Backtest trades are always persisted with is_live=false. Re-running a backtest on the
    same day will update existing backtest trades (identified by trade_alert_confidence_id)
    rather than creating duplicates. Live trades (is_live=true) are never touched.

    Params:
        date: Single date (YYYY-MM-DD)
        date_range: {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}
        trade_alert_qualification: Override qualification config
        mode: Trading mode (scalper, runner, trailing, aggressive)
    """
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

    eod_risk = params.get("eod_risk_close", config.get("eod_risk_close", {}))
    eod_risk_enabled = eod_risk.get("enabled", False)
    eod_risk_minutes = eod_risk.get("minutes_before_close", 1)
    eod_risk_min_itm = eod_risk.get("min_itm_points", 5)

    tz = trading_engine.tz

    trade_alert_qualifier = TradeAlertQualifier(qualifier_config, tz)

    # Load signals
    custom_signals_csv = params.get("custom_signals")

    if custom_signals_csv:
        signals = _parse_custom_signals(custom_signals_csv, backtest_date, tz)
    else:
        raw_signals = await db_pool.fetch(
            """
            SELECT a.id, a.ticker, a.direction, a.price,
                   a.source, a.tv_alert_message, a.created_at as timestamp,
                   c.raw_score as stored_confidence
            FROM trade_alerts a
            LEFT JOIN trade_alert_confidences c ON c.alert_id = a.id
            WHERE a.ticker = 'SPX'
              AND DATE(a.created_at AT TIME ZONE $1) = $2
              AND a.direction IS NOT NULL
            ORDER BY a.created_at
        """,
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
    # This replaces the inline helper functions that duplicated this logic.
    # =======================================================================
    # Use "SPX" for levels - this matches how levels are stored in the database
    level_ticker = "SPX"
    historical_context = await load_historical_context(db_pool, backtest_date, level_ticker, tz)

    if not historical_context.prices:
        return {"error": f"No price data for {date_str}"}

    # Price timeline for interleaved processing
    price_timeline = historical_context.prices  # List of (timestamp, price) tuples

    # =======================================================================
    # OPTION PRICING HELPERS
    # Optimization: Only call ThetaData at trade entry/exit, not on every
    # price tick during P&L monitoring. This dramatically reduces API calls
    # while maintaining accuracy for final P&L calculations.
    # =======================================================================

    # Entry/Exit: Use DB + ThetaData for accurate historical prices
    async def get_option_quote_real(underlying, strike, option_type, simulation_timestamp):
        """Get option quote from DB/ThetaData - use for entry and exit only."""
        quote = await trading_engine._get_option_quote(
            Decimal(str(underlying)),
            Decimal(str(strike)),
            option_type,
            simulation_timestamp.time(),
            simulation_timestamp=simulation_timestamp,
            skip_thetadata=False,  # Allow ThetaData for accurate entry/exit prices
        )
        return quote

    # Monitoring: Use DB or Black-Scholes for fast P&L estimation during trade
    async def get_option_price_estimated(underlying, strike, option_type, simulation_timestamp):
        """Get estimated option price - use for P&L monitoring."""
        quote = await trading_engine._get_option_quote(
            Decimal(str(underlying)),
            Decimal(str(strike)),
            option_type,
            simulation_timestamp.time(),
            simulation_timestamp=simulation_timestamp,
            skip_thetadata=True,  # Skip ThetaData during monitoring for speed
        )
        return float(quote.price)

    async def get_option_price_real(underlying, strike, option_type, simulation_timestamp):
        """Get real option price with ThetaData - use for entry and exit only."""
        quote = await get_option_quote_real(underlying, strike, option_type, simulation_timestamp)
        return float(quote.price)

    # =======================================================================
    # CLEANUP: Delete existing backtest data for this date
    # This ensures clean state and prevents conflicts with previous runs
    # =======================================================================
    await _cleanup_backtest_data(db_pool, backtest_date, tz)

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
    for event_ts, event_type, event_data in timeline:
        ts_tz = event_ts.astimezone(tz) if event_ts.tzinfo else tz.localize(event_ts)
        current_time = ts_tz.time()

        # Skip events outside market hours
        if current_time < trading_engine.market_open:
            continue

        # ===================================================================
        # PRICE EVENT: Check exits via TradeManager (per architectural principle)
        # ===================================================================
        if event_type == "price":
            price = event_data
            historical_context.current_time = ts_tz

            # Query current open trades from DB
            db_open_trades = await trading_engine.trade_repo.get_open_trades_by_ticker(
                "SPX", include_live=True, account_name=BACKTEST_ACCOUNT
            )

            # Skip if no open trades (major performance optimization)
            if not db_open_trades:
                continue

            # EOD risk close - close near-OTM options before market close
            if eod_risk_enabled:
                risk_time = (
                    datetime.combine(backtest_date, trading_engine.market_close)
                    - timedelta(minutes=eod_risk_minutes)
                ).time()

                if current_time >= risk_time and current_time < trading_engine.market_close:
                    for trade in db_open_trades:
                        strike = float(trade["strike"])
                        opt_type = trade["option_type"]

                        if opt_type == "call":
                            itm_amount = price - strike
                        else:
                            itm_amount = strike - price

                        if itm_amount < eod_risk_min_itm:
                            # Get exit quote and close via TradeManager
                            exit_quote = await get_option_quote_real(price, strike, opt_type, ts_tz)
                            from decimal import Decimal

                            await trading_engine.close_trade(
                                trade["id"],
                                Decimal(str(price)),
                                exit_quote,
                                "eod_risk",
                                historical_context,
                            )
                            _, pnl_pct, _ = calculate_pnl(
                                float(trade["entry_option_price"]),
                                float(exit_quote.price),
                                use_decimal=False,
                            )
                            trade_log.append(
                                f"{ts_tz.strftime('%H:%M')} CLOSE {opt_type.upper()} {strike} - EOD risk ({pnl_pct:+.0f}%)"
                            )

            # Settlement - close all trades at market close
            if current_time >= trading_engine.market_close:
                # Re-query in case EOD risk closed some
                db_open_trades = await trading_engine.trade_repo.get_open_trades_by_ticker(
                    "SPX", include_live=True, account_name=BACKTEST_ACCOUNT
                )
                for trade in db_open_trades:
                    strike = float(trade["strike"])
                    opt_type = trade["option_type"]
                    exit_quote = await get_option_quote_real(price, strike, opt_type, ts_tz)
                    from decimal import Decimal

                    await trading_engine.close_trade(
                        trade["id"],
                        Decimal(str(price)),
                        exit_quote,
                        "settlement",
                        historical_context,
                    )
                    _, pnl_pct, _ = calculate_pnl(
                        float(trade["entry_option_price"]),
                        float(exit_quote.price),
                        use_decimal=False,
                    )
                    trade_log.append(
                        f"{ts_tz.strftime('%H:%M')} SETTLE {opt_type.upper()} {strike} ({pnl_pct:+.0f}%)"
                    )
                continue

            # Normal exit monitoring - use FAST Black-Scholes estimation
            # Only fetch real ThetaData price when we actually exit
            from core.exit_checker import check_ema_exit, check_exit_conditions
            from decimal import Decimal

            for trade in db_open_trades:
                strike = float(trade["strike"])
                opt_type = trade["option_type"]
                entry_option = float(trade["entry_option_price"])

                # Use estimated price for P&L monitoring (fast Black-Scholes, no API call)
                estimated_option = await get_option_price_estimated(price, strike, opt_type, ts_tz)
                _, pnl_pct, _ = calculate_pnl(entry_option, estimated_option, use_decimal=False)

                # Track peak and drawdown in DB
                peak_pnl = float(trade.get("peak_pnl_pct") or 0)
                max_dd = float(trade.get("max_drawdown_pct") or 0)
                if pnl_pct > peak_pnl:
                    await trading_engine.trade_repo.update_peak_pnl(
                        trade["id"], Decimal(str(pnl_pct))
                    )
                if pnl_pct < max_dd:
                    await trading_engine.trade_repo.update_max_drawdown(
                        trade["id"], Decimal(str(pnl_pct))
                    )

                # Get stop/target from trade
                trade_stop = float(trade.get("stop_loss_pct") or stop_loss)
                trade_target = (
                    float(trade["profit_target_pct"])
                    if trade.get("profit_target_pct")
                    else profit_target
                )
                breakeven_triggered = trade.get("breakeven_triggered", False)

                exit_result = check_exit_conditions(
                    pnl_pct=pnl_pct,
                    peak_pnl_pct=max(peak_pnl, pnl_pct),
                    profit_target=trade_target,
                    stop_loss=trade_stop,
                    breakeven_config=be_config if be_enabled else {"enabled": False},
                    trailing_config=trail_config,
                    breakeven_triggered=breakeven_triggered,
                    minutes_to_close=9999,
                    num_open_trades=len(db_open_trades),
                    scale_out_pct=100.0,
                )

                if exit_result.breakeven_just_triggered:
                    await trading_engine.trade_repo.update_breakeven_triggered(trade["id"])
                    trade_log.append(
                        f"{ts_tz.strftime('%H:%M')} BE triggered for {opt_type.upper()} {strike} at {pnl_pct:.0f}%"
                    )

                # EMA exit check
                ema_exit_reason = None
                if not exit_result.should_exit and ema_exit_config:
                    # Support both old format (just number) and new format (dict)
                    if isinstance(ema_exit_config, dict):
                        ema_period = ema_exit_config.get("ema")
                    else:
                        ema_period = ema_exit_config
                    if ema_period:
                        ema_name = f"5m{ema_period}EMA"
                        ema_level = historical_context.get_level(level_ticker, ema_name)
                        if ema_level:
                            trade_direction = "bullish" if opt_type == "call" else "bearish"
                            ema_exit_reason = check_ema_exit(
                                direction=trade_direction,
                                current_price=price,
                                ema_price=ema_level,
                            )
                            if ema_exit_reason:
                                ema_exit_reason = f"lost_5m{ema_period}ema"

                final_exit_reason = (
                    exit_result.exit_reason if exit_result.should_exit else ema_exit_reason
                )

                if exit_result.should_exit or ema_exit_reason:
                    # Exit triggered - NOW fetch real ThetaData price for accurate P&L
                    exit_quote = await get_option_quote_real(price, strike, opt_type, ts_tz)
                    await trading_engine.close_trade(
                        trade["id"],
                        Decimal(str(price)),
                        exit_quote,
                        final_exit_reason,
                        historical_context,
                    )
                    _, final_pnl_pct, _ = calculate_pnl(
                        entry_option, float(exit_quote.price), use_decimal=False
                    )
                    trade_log.append(
                        f"{ts_tz.strftime('%H:%M')} CLOSE {opt_type.upper()} {strike} - {final_exit_reason} ({final_pnl_pct:+.0f}%)"
                    )

            continue  # Done with price event

        # ===================================================================
        # SIGNAL EVENT: Process trade alert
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

        # Continue with signal qualification and trade opening logic
        skip_qualification = params.get("skip_qualification", False)

        if skip_qualification:
            from core.trade_alert_qualifier import TradeAlertQualificationResult

            raw_confidence = signal["confidence"] or 50
            qualification_result = TradeAlertQualificationResult(
                action="accept",
                confidence=raw_confidence,
                original_confidence=raw_confidence,
                tags=["raw_signal"],
                skip_reason=None,
            )
        else:
            # Use HistoricalTimeContext for historical data lookups
            historical_context.current_time = signal_time
            levels = historical_context.get_levels(level_ticker)
            active_fvgs = historical_context.get_active_zones(level_ticker)

            qualification_result = trade_alert_qualifier.process(
                alert={
                    "direction": direction,
                    "confidence": signal["confidence"] or 50,
                    "price": price,
                },
                levels=levels,
                current_price=price,
                fvg_zones=active_fvgs,
                alert_time=signal_time,
            )

        qualification_results.append(
            {
                "signal_id": signal.get("id"),
                "direction": direction,
                "raw_confidence": signal["confidence"] or 50,
                "qualified_confidence": qualification_result.confidence,
                "tags": qualification_result.tags,
                "qualification_trace": getattr(qualification_result, "qualification_trace", None),
                "levels": historical_context.get_levels_at(signal_time, level_ticker)
                if not skip_qualification
                else {},
            }
        )

        if qualification_result.action == "skip":
            skipped_alerts.append(
                {
                    "time": signal_time.isoformat(),
                    "direction": direction,
                    "original_confidence": qualification_result.original_confidence,
                    "qualified_confidence": qualification_result.confidence,
                    "reason": qualification_result.skip_reason,
                    "tags": qualification_result.tags,
                }
            )
            trade_log.append(
                f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - {qualification_result.skip_reason} (conf: {qualification_result.original_confidence} -> {qualification_result.confidence})"
            )
            continue

        # Apply tag whitelist filter
        tag_whitelist = params.get("tag_whitelist", [])
        if tag_whitelist:
            has_whitelisted_tag = any(tag in tag_whitelist for tag in qualification_result.tags)
            if not has_whitelisted_tag:
                skipped_alerts.append(
                    {
                        "time": signal_time.isoformat(),
                        "direction": direction,
                        "original_confidence": qualification_result.original_confidence,
                        "qualified_confidence": qualification_result.confidence,
                        "reason": "tag whitelist filter (no whitelisted tags)",
                        "tags": qualification_result.tags,
                    }
                )
                trade_log.append(
                    f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - tag whitelist filter (tags: {qualification_result.tags})"
                )
                continue

        # Apply tag blacklist filter
        tag_blacklist = params.get("tag_blacklist", [])
        if tag_blacklist:
            has_blacklisted_tag = any(tag in tag_blacklist for tag in qualification_result.tags)
            if has_blacklisted_tag:
                blacklisted_tags = [
                    tag for tag in qualification_result.tags if tag in tag_blacklist
                ]
                skipped_alerts.append(
                    {
                        "time": signal_time.isoformat(),
                        "direction": direction,
                        "original_confidence": qualification_result.original_confidence,
                        "qualified_confidence": qualification_result.confidence,
                        "reason": f"tag blacklist filter ({', '.join(blacklisted_tags)})",
                        "tags": qualification_result.tags,
                    }
                )
                trade_log.append(
                    f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - tag blacklist filter ({', '.join(blacklisted_tags)})"
                )
                continue

        # Check minimum confidence threshold
        min_confidence = qualifier_config.get("min_confidence", 0)
        if qualification_result.confidence < min_confidence:
            skipped_alerts.append(
                {
                    "time": signal_time.isoformat(),
                    "direction": direction,
                    "original_confidence": qualification_result.original_confidence,
                    "qualified_confidence": qualification_result.confidence,
                    "reason": f"qualified_confidence ({qualification_result.confidence}) below minimum ({min_confidence})",
                    "tags": qualification_result.tags,
                }
            )
            trade_log.append(
                f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - below min_confidence {min_confidence} (conf: {qualification_result.original_confidence} -> {qualification_result.confidence})"
            )
            continue

        # Check max open trades from DB
        db_open_trades = await trading_engine.trade_repo.get_open_trades_by_ticker(
            "SPX", include_live=True, account_name=BACKTEST_ACCOUNT
        )
        if len(db_open_trades) >= max_open:
            continue

        option_type = "call" if direction == "bullish" else "put"
        historical_context.current_time = signal_time

        # NOTE: EMA exits are now handled by check_open_trades() on price events
        # NOTE: Direction change closing is handled by TradeManager.open_trade()

        # ===================================================================
        # OPEN TRADE VIA TRADEMANAGER (per architectural principle)
        # This ensures:
        # - Trade is persisted to DB
        # - Alert is marked as traded
        # - Direction change closing is handled
        # ===================================================================

        # Get the alert_id for this signal (it's already stored in DB)
        alert_id = signal.get("id")

        # Store confidence record via trading_engine if not already done
        # For backtests, check if alert already has a confidence record (from live processing)
        # If so, reuse that ID to avoid duplicate confidence records
        confidence_id = None
        if alert_id:
            try:
                # Check if confidence already exists for this alert
                existing = await trading_engine.alerts_repo.get_confidence_with_alert(alert_id)
                if existing:
                    confidence_id = existing.get("id")
                    log_debug(f"Reusing existing confidence {confidence_id} for alert {alert_id}")
                else:
                    confidence_id = await trading_engine.store_confidence(
                        alert_id,
                        qualification_result.original_confidence,
                        qualification_result,
                    )
            except Exception as e:
                log_error(f"Failed to store confidence for alert {alert_id}: {e}")

        # Build alert dict for open_trade
        alert_dict = {
            "ticker": "SPX",
            "direction": direction,
            "price": price,
            "confidence": qualification_result.original_confidence,
        }

        try:
            # Open trade via TradeManager - this:
            # 1. Creates trade in DB
            # 2. Marks alert as traded
            # 3. Handles direction change closing
            # Set the historical context time for this trade
            historical_context.current_time = signal_time
            db_trade = await trading_engine.open_trade(
                alert_id=alert_id,
                alert=alert_dict,
                confidence_id=confidence_id,
                qualification_tags=qualification_result.tags,
                account_name=BACKTEST_ACCOUNT,
                ticker="SPX",
                historical_context=historical_context,
                backtest_run_id=params.get("backtest_run_id"),
            )

            strike = float(db_trade["strike"])
            entry_option = float(db_trade["entry_option_price"])
            trade_log.append(
                f"{signal_time.strftime('%H:%M')} OPEN {option_type.upper()} {strike} @ ${entry_option:.2f} "
                f"(conf: {qualification_result.original_confidence} -> {qualification_result.confidence}, "
                f"tags: {qualification_result.tags})"
            )

        except Exception as e:
            log_error(f"Failed to open trade via TradeManager: {e}")
            trade_log.append(
                f"{signal_time.strftime('%H:%M')} FAILED TO OPEN {option_type.upper()} - {e}"
            )

    # =======================================================================
    # CALCULATE STATS FROM DATABASE
    # Trades are now created and closed via TradeManager, query DB for results
    # =======================================================================
    closed_trades = await _get_closed_backtest_trades(db_pool, backtest_date, tz)

    if not closed_trades:
        return {
            "date": date_str,
            "params": params,
            "alerts_found": len(signals),
            "alerts_skipped": len(skipped_alerts),
            "trades": 0,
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
            "eod_risk_close": eod_risk if eod_risk_enabled else None,
        },
        "alerts_found": len(signals),
        "alerts_skipped": len(skipped_alerts),
        "trades": len(closed_trades),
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


def _parse_custom_signals(custom_signals_csv: str, backtest_date: date, tz) -> list:
    """Parse custom signals from CSV."""
    signals = []
    lines = custom_signals_csv.strip().split("\n")

    first_data_line = None
    for line in lines:
        if line and not line.startswith("time,") and not line.startswith("ticker,"):
            first_data_line = line
            break

    is_tv_log_format = first_data_line and first_data_line.startswith("[")

    if is_tv_log_format:
        for line in lines:
            if not line or line.startswith("ticker,") or line.startswith("[2024"):
                continue

            match = re.match(r"\[([^\]]+)\]:\s*(.+)", line)
            if not match:
                continue

            timestamp_str, csv_data = match.groups()
            signal_dt = datetime.fromisoformat(timestamp_str)
            signal_dt_utc = signal_dt.astimezone(pytz.UTC)

            parts = csv_data.split(",", 5)

            if ":" in parts[0] and len(parts[0].strip()) <= 5:
                if len(parts) < 5:
                    continue
                ticker = parts[1].strip()
                direction = parts[2].strip()
                price = float(parts[3].strip())
                confidence = int(parts[4].strip())
                message = parts[5].strip() if len(parts) > 5 else ""
            else:
                if len(parts) < 4:
                    continue
                ticker = parts[0].strip()
                direction = parts[1].strip()
                price = float(parts[2].strip())
                confidence = int(parts[3].strip())
                message = parts[4].strip() if len(parts) > 4 else ""

            signals.append(
                {
                    "id": None,
                    "ticker": ticker,
                    "source": "custom",
                    "message": message,
                    "direction": direction,
                    "confidence": confidence,
                    "price": price,
                    "alert_type": "signal",
                    "timestamp": signal_dt_utc,
                }
            )
    else:
        reader = csv.DictReader(io.StringIO(custom_signals_csv.strip()))
        pacific = pytz.timezone(str(tz))

        for row in reader:
            time_str = row["time"].strip()
            hours, minutes = time_str.split(":")

            signal_dt = pacific.localize(
                datetime(
                    backtest_date.year,
                    backtest_date.month,
                    backtest_date.day,
                    int(hours),
                    int(minutes),
                    0,
                )
            )
            signal_dt_utc = signal_dt.astimezone(pytz.UTC)

            signals.append(
                {
                    "id": None,
                    "ticker": row.get("ticker", "SPX").strip(),
                    "source": "custom",
                    "message": row.get("message", "").strip(),
                    "direction": row["direction"].strip(),
                    "confidence": int(row["confidence"]),
                    "price": float(row["price"]),
                    "alert_type": "signal",
                    "timestamp": signal_dt_utc,
                }
            )

    return signals


# NOTE: _persist_confidences and _persist_trades functions removed
# Trades and confidences are now created via TradeManager during replay
# This ensures proper linkage with alerts (mark_alert_traded) and consistent data
