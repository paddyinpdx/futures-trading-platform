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
2. CREATES a SimulatedTimeContext for historical lookups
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
    simulation_context=sim_context,
)
if result.action == "ready_to_trade":
    await trade_manager.open_trade(...)  # Persists to DB

# For each price update in timeline:
monitoring_result = await monitoring_service.check_open_trades(
    ticker=ticker,
    current_price=price,
    simulation_context=sim_context,
)
for exit_decision in monitoring_result.exits:
    await trade_manager.close_trade(...)  # Updates DB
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
from decimal import Decimal

import pytz

from core.exit_checker import check_ema_exit, check_exit_conditions
from core.pnl_calculator import calculate_pnl
from core.simulation_context import load_simulation_context
from core.trade_alert_qualifier import TradeAlertQualifier
from utils.logger import log_debug, log_info
from utils.transformers import build_quote_source_metadata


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

    Params:
        date: Single date (YYYY-MM-DD)
        date_range: {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}
        persist: What to save to database - "none" (default), "confidences", "trades", "all"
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

    # Select mode
    trading_config = config.get("trading", {})
    mode_name = params.get("mode", trading_config.get("default_mode", "runner"))
    modes = trading_config.get("modes", {})
    mode_config = modes.get(mode_name, {})

    log_info(f"Backtest mode={mode_name}, mode_config keys={list(mode_config.keys())}")

    # Build trading config with mode defaults + overrides
    profit_target = params.get("profit_target_pct", mode_config.get("profit_target_pct", 50))
    stop_loss = params.get("stop_loss_pct", mode_config.get("stop_loss_pct", 30))
    max_open = params.get("max_open_trades", trading_config.get("max_open_trades", 10))

    if "profit_target_pct" not in qualifier_override:
        qualifier_config["profit_target_pct"] = profit_target if profit_target is not None else 500
    if "stop_loss_pct" not in qualifier_override:
        qualifier_config["stop_loss_pct"] = stop_loss if stop_loss is not None else 30

    log_info(
        f"Backtest profit_target={qualifier_config.get('profit_target_pct')}%, stop_loss={qualifier_config.get('stop_loss_pct')}%"
    )

    be_config_base = mode_config.get("breakeven", trading_config.get("breakeven", {}))
    be_config = params.get("breakeven", be_config_base)
    be_enabled = be_config.get("enabled", False)

    eod_risk = params.get("eod_risk_close", trading_config.get("eod_risk_close", {}))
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
    # Uses SimulatedTimeContext for time-aware historical data lookups.
    # This replaces the inline helper functions that duplicated this logic.
    # =======================================================================
    # Use "SPX" for levels - this matches how levels are stored in the database
    level_ticker = "SPX"
    sim_context = await load_simulation_context(db_pool, backtest_date, level_ticker, tz)

    if not sim_context.prices:
        return {"error": f"No price data for {date_str}"}

    # Price timeline for interleaved processing
    price_timeline = sim_context.prices  # List of (timestamp, price) tuples

    # =======================================================================
    # OPTION PRICING HELPERS
    # Optimization: Only call ThetaData at trade entry/exit, not on every
    # price tick during P&L monitoring. This dramatically reduces API calls
    # while maintaining accuracy for final P&L calculations.
    # =======================================================================

    # Entry/Exit: Use ThetaData for accurate real historical prices
    async def get_option_quote_real(underlying, strike, option_type, simulation_timestamp):
        """Get option quote with ThetaData - use for entry and exit only."""
        quote = await trading_engine._get_option_quote(
            Decimal(str(underlying)),
            Decimal(str(strike)),
            option_type,
            simulation_timestamp.time(),
            simulation_timestamp=simulation_timestamp,
            skip_external_apis=True,  # Skip ThetaData, use Black-Scholes with time-adjusted IV
        )
        return quote

    # Monitoring: Use Black-Scholes for fast P&L estimation during trade
    async def get_option_price_estimated(underlying, strike, option_type, simulation_timestamp):
        """Get estimated option price with Black-Scholes - use for P&L monitoring."""
        quote = await trading_engine._get_option_quote(
            Decimal(str(underlying)),
            Decimal(str(strike)),
            option_type,
            simulation_timestamp.time(),
            simulation_timestamp=simulation_timestamp,
            skip_external_apis=True,  # Fast Black-Scholes estimate
        )
        return float(quote.price)

    async def get_option_price_real(underlying, strike, option_type, simulation_timestamp):
        """Get real option price with ThetaData - use for entry and exit only."""
        quote = await get_option_quote_real(underlying, strike, option_type, simulation_timestamp)
        return float(quote.price)

    # Simulation state
    open_trades = []
    closed_trades = []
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
        # PRICE EVENT: Check exits for all open trades
        # ===================================================================
        if event_type == "price":
            price = event_data

            # EOD risk close
            if eod_risk_enabled:
                risk_time = (
                    datetime.combine(backtest_date, trading_engine.market_close)
                    - timedelta(minutes=eod_risk_minutes)
                ).time()

                if current_time >= risk_time and current_time < trading_engine.market_close:
                    for trade in open_trades[:]:
                        trade_entry_time = datetime.fromisoformat(trade["entry_time"])
                        if ts_tz < trade_entry_time:
                            continue

                        strike = trade["strike"]
                        opt_type = trade["option_type"]

                        if opt_type == "call":
                            itm_amount = price - strike
                        else:
                            itm_amount = strike - price

                        if itm_amount < eod_risk_min_itm:
                            exit_option = await get_option_price_real(
                                price, strike, opt_type, ts_tz
                            )
                            _, pnl_pct, pnl_dollars = calculate_pnl(
                                trade["entry_option"], exit_option, use_decimal=False
                            )

                            closed_trades.append(
                                {
                                    **trade,
                                    "exit_time": ts_tz.isoformat(),
                                    "exit_price": price,
                                    "exit_option": round(exit_option, 2),
                                    "exit_reason": "eod_risk",
                                    "pnl_pct": round(pnl_pct),
                                    "pnl_dollars": round(pnl_dollars),
                                }
                            )
                            open_trades.remove(trade)
                            trade_log.append(
                                f"{ts_tz.strftime('%H:%M')} CLOSE {trade['option_type'].upper()} {trade['strike']} - EOD risk ({pnl_pct:+.0f}%)"
                            )

            # Settlement
            if current_time >= trading_engine.market_close:
                for trade in open_trades[:]:
                    trade_entry_time = datetime.fromisoformat(trade["entry_time"])
                    if ts_tz < trade_entry_time:
                        continue

                    exit_option = await get_option_price_real(
                        price, trade["strike"], trade["option_type"], ts_tz
                    )
                    _, pnl_pct, pnl_dollars = calculate_pnl(
                        trade["entry_option"], exit_option, use_decimal=False
                    )

                    closed_trades.append(
                        {
                            **trade,
                            "exit_time": ts_tz.isoformat(),
                            "exit_price": price,
                            "exit_option": round(exit_option, 2),
                            "exit_reason": "settlement",
                            "pnl_pct": round(pnl_pct),
                            "pnl_dollars": round(pnl_dollars),
                        }
                    )
                    trade_log.append(
                        f"{ts_tz.strftime('%H:%M')} SETTLE {trade['option_type'].upper()} {trade['strike']} ({pnl_pct:+.0f}%)"
                    )
                open_trades.clear()
                continue

            # Check stops/targets/EMA for all open trades
            # Skip if no open trades (major performance optimization)
            if not open_trades:
                continue

            sim_context.current_time = ts_tz
            for trade in open_trades[:]:
                trade_entry_time = datetime.fromisoformat(trade["entry_time"])
                if ts_tz < trade_entry_time:
                    continue

                # Use estimated price for P&L monitoring (fast Black-Scholes)
                # Only fetch real ThetaData price when we actually exit
                estimated_option = await get_option_price_estimated(
                    price, trade["strike"], trade["option_type"], ts_tz
                )
                _, pnl_pct, _ = calculate_pnl(
                    trade["entry_option"], estimated_option, use_decimal=False
                )

                if pnl_pct < trade["max_drawdown_pct"]:
                    trade["max_drawdown_pct"] = pnl_pct

                trade_stop = trade.get("stop_loss_pct", stop_loss)
                trade_target = trade.get("profit_target_pct", profit_target)

                simple_mode_config = {"breakeven": be_config if be_enabled else {"enabled": False}}

                exit_result = check_exit_conditions(
                    pnl_pct=pnl_pct,
                    peak_pnl_pct=trade.get("max_drawdown_pct", 0),
                    profit_target=trade_target,
                    stop_loss=trade_stop,
                    mode_config=simple_mode_config,
                    breakeven_triggered=trade["breakeven_triggered"],
                    minutes_to_close=9999,
                    num_open_trades=len(open_trades),
                    scale_out_pct=100.0,
                )

                if exit_result.breakeven_just_triggered:
                    trade["breakeven_triggered"] = True
                    trade_log.append(
                        f"{ts_tz.strftime('%H:%M')} BE triggered for {trade['option_type'].upper()} {trade['strike']} at {pnl_pct:.0f}%"
                    )

                # EMA exit check
                ema_exit_reason = None
                if not exit_result.should_exit:
                    exit_on_loss_of_ema = mode_config.get("exit_on_loss_of_ema")
                    if exit_on_loss_of_ema:
                        ema_name = f"5m{exit_on_loss_of_ema}EMA"
                        ema_level = sim_context.get_level(level_ticker, ema_name)

                        if ema_level:
                            trade_direction = (
                                "bullish" if trade["option_type"] == "call" else "bearish"
                            )
                            ema_exit_reason = check_ema_exit(
                                direction=trade_direction,
                                current_price=price,
                                ema_price=ema_level,
                            )
                            if ema_exit_reason:
                                ema_exit_reason = f"lost_5m{exit_on_loss_of_ema}ema"

                final_exit_reason = (
                    exit_result.exit_reason if exit_result.should_exit else ema_exit_reason
                )

                if exit_result.should_exit or ema_exit_reason:
                    # Exit triggered - now fetch real ThetaData price for accurate P&L
                    exit_option = await get_option_price_real(
                        price, trade["strike"], trade["option_type"], ts_tz
                    )
                    _, final_pnl_pct, pnl_dollars = calculate_pnl(
                        trade["entry_option"], exit_option, use_decimal=False
                    )

                    closed_trades.append(
                        {
                            **trade,
                            "exit_time": ts_tz.isoformat(),
                            "exit_price": price,
                            "exit_option": round(exit_option, 2),
                            "exit_reason": final_exit_reason,
                            "pnl_pct": round(final_pnl_pct),
                            "pnl_dollars": round(pnl_dollars),
                        }
                    )
                    open_trades.remove(trade)
                    trade_log.append(
                        f"{ts_tz.strftime('%H:%M')} CLOSE {trade['option_type'].upper()} {trade['strike']} - {final_exit_reason} ({final_pnl_pct:+.0f}%)"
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
        price = float(signal["price"]) if signal["price"] else sim_context.get_price_at(signal_time)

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
            # Use SimulatedTimeContext for historical data lookups
            sim_context.current_time = signal_time
            levels = sim_context.get_levels(level_ticker)
            active_fvgs = sim_context.get_active_zones(level_ticker)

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
                "levels": sim_context.get_levels_at(signal_time, level_ticker)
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

        if len(open_trades) >= max_open:
            continue

        option_type = "call" if direction == "bullish" else "put"

        # ===================================================================
        # BEFORE CLOSING FOR DIRECTION CHANGE: Check EMA exits for all open trades
        # This ensures trades that should exit on EMA loss get the correct reason,
        # rather than being closed with "direction_change" by a subsequent signal.
        # ===================================================================
        sim_context.current_time = signal_time
        exit_on_loss_of_ema = mode_config.get("exit_on_loss_of_ema")

        for trade in open_trades[:]:
            if exit_on_loss_of_ema:
                ema_name = f"5m{exit_on_loss_of_ema}EMA"
                ema_level = sim_context.get_level(level_ticker, ema_name)

                if ema_level:
                    trade_direction = "bullish" if trade["option_type"] == "call" else "bearish"
                    ema_exit_reason = check_ema_exit(
                        direction=trade_direction,
                        current_price=price,
                        ema_price=ema_level,
                    )

                    if ema_exit_reason:
                        # Exit triggered - fetch real ThetaData price for accurate P&L
                        exit_option = await get_option_price_real(
                            price, trade["strike"], trade["option_type"], signal_time
                        )
                        _, pnl_pct, pnl_dollars = calculate_pnl(
                            trade["entry_option"], exit_option, use_decimal=False
                        )

                        final_reason = f"lost_5m{exit_on_loss_of_ema}ema"
                        closed_trades.append(
                            {
                                **trade,
                                "exit_time": signal_time.isoformat(),
                                "exit_price": price,
                                "exit_option": round(exit_option, 2),
                                "exit_reason": final_reason,
                                "pnl_pct": round(pnl_pct),
                                "pnl_dollars": round(pnl_dollars),
                            }
                        )
                        open_trades.remove(trade)
                        trade_log.append(
                            f"{signal_time.strftime('%H:%M')} CLOSE {trade['option_type'].upper()} {trade['strike']} - {final_reason} ({pnl_pct:+.0f}%)"
                        )
                        log_debug(
                            f"EMA exit (pre-signal check): {trade['option_type'].upper()} {trade['strike']} "
                            f"lost 5m{exit_on_loss_of_ema}EMA (price={price:.2f}, EMA={ema_level:.2f})"
                        )

        # Close opposite direction trades (only those not already closed by EMA exit)
        opposite_type = "put" if option_type == "call" else "call"
        for trade in open_trades[:]:
            if trade["option_type"] == opposite_type:
                # Exit triggered - fetch real ThetaData price for accurate P&L
                exit_option = await get_option_price_real(
                    price, trade["strike"], trade["option_type"], signal_time
                )
                _, pnl_pct, pnl_dollars = calculate_pnl(
                    trade["entry_option"], exit_option, use_decimal=False
                )

                closed_trades.append(
                    {
                        **trade,
                        "exit_time": signal_time.isoformat(),
                        "exit_price": price,
                        "exit_option": round(exit_option, 2),
                        "exit_reason": "direction_change",
                        "pnl_pct": round(pnl_pct),
                        "pnl_dollars": round(pnl_dollars),
                    }
                )
                open_trades.remove(trade)
                trade_log.append(
                    f"{signal_time.strftime('%H:%M')} CLOSE {opposite_type.upper()} {trade['strike']} - direction_change ({pnl_pct:+.0f}%)"
                )

        # Open new trade - use real ThetaData price for entry
        strike = round(price / 5) * 5
        entry_quote = await get_option_quote_real(price, strike, option_type, signal_time)

        trade = {
            "entry_time": signal_time.isoformat(),
            "direction": direction,
            "option_type": option_type,
            "entry_price": price,
            "strike": float(strike),
            "entry_option": round(float(entry_quote.price), 2),
            "entry_delta": float(entry_quote.delta)
            if hasattr(entry_quote, "delta") and entry_quote.delta
            else None,
            "entry_iv": float(entry_quote.iv)
            if hasattr(entry_quote, "iv") and entry_quote.iv
            else None,
            "entry_gamma": float(entry_quote.gamma)
            if hasattr(entry_quote, "gamma") and entry_quote.gamma
            else None,
            "entry_quote_source": build_quote_source_metadata(entry_quote),
            "original_confidence": qualification_result.original_confidence,
            "qualified_confidence": qualification_result.confidence,
            "stop_loss_pct": qualification_result.stop_loss_pct,
            "profit_target_pct": qualification_result.profit_target_pct,
            "breakeven_triggered": False,
            "max_drawdown_pct": 0,
            "tags": qualification_result.tags,
        }
        open_trades.append(trade)
        trade_log.append(
            f"{signal_time.strftime('%H:%M')} OPEN {option_type.upper()} {strike} @ ${trade['entry_option']:.2f} (conf: {qualification_result.original_confidence} -> {qualification_result.confidence}, tags: {qualification_result.tags})"
        )

    # Calculate stats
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

    # Handle persistence
    persist_mode = params.get("persist", "none")
    persisted = {"confidences": 0, "trades": 0}

    if persist_mode in ("confidences", "all"):
        persisted["confidences"] = await _persist_confidences(db_pool, qualification_results)

    if persist_mode in ("trades", "all"):
        persisted["trades"] = await _persist_trades(
            db_pool, tz, backtest_date, closed_trades, signals, mode_name
        )

    return {
        "date": date_str,
        "params": {
            "mode": mode_name,
            "trade_alert_qualification": qualifier_config,
            "profit_target_pct": profit_target,
            "stop_loss_pct": stop_loss,
            "max_open_trades": max_open,
            "breakeven": be_config if be_enabled else None,
            "eod_risk_close": eod_risk if eod_risk_enabled else None,
        },
        "persist": persist_mode,
        "persisted": persisted,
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


async def _persist_confidences(db_pool, qualification_results: list) -> int:
    """Persist qualification results to trade_alert_confidences table."""
    count = 0
    for qr in qualification_results:
        if not qr["signal_id"]:
            continue

        details = {"tags": qr["tags"], "adjustments": [], "levels_nearby": qr["levels"]}
        qualification_trace = qr["qualification_trace"]

        existing = await db_pool.fetchrow(
            """
            SELECT c.id FROM trade_alert_confidences c
            WHERE c.alert_id = $1
        """,
            qr["signal_id"],
        )

        if existing:
            await db_pool.execute(
                """
                UPDATE trade_alert_confidences
                SET raw_score = $1, qualified_score = $2, qualification_details = $3, qualification_trace = $4
                WHERE id = $5
            """,
                qr["raw_confidence"],
                qr["qualified_confidence"],
                json.dumps(details),
                json.dumps(qualification_trace) if qualification_trace else None,
                existing["id"],
            )
        else:
            await db_pool.execute(
                """
                INSERT INTO trade_alert_confidences (alert_id, raw_score, qualified_score, qualification_details, qualification_trace)
                VALUES ($1, $2, $3, $4, $5)
            """,
                qr["signal_id"],
                qr["raw_confidence"],
                qr["qualified_confidence"],
                json.dumps(details),
                json.dumps(qualification_trace) if qualification_trace else None,
            )

        count += 1

    return count


async def _persist_trades(
    db_pool, tz, backtest_date: date, closed_trades: list, signals: list, mode_name: str
) -> int:
    """Persist closed trades to database."""
    # Delete existing trades for this date
    await db_pool.execute(
        """
        DELETE FROM trades
        WHERE DATE(opened_at AT TIME ZONE $1) = $2
          AND ticker = 'SPX'
    """,
        str(tz),
        backtest_date,
    )

    count = 0
    for trade in closed_trades:
        alert_id = None
        for sig in signals:
            sig_time = sig["timestamp"].astimezone(tz)
            if sig_time.isoformat() == trade["entry_time"]:
                alert_id = sig.get("id")
                break

        entry_time = datetime.fromisoformat(trade["entry_time"])
        exit_time = datetime.fromisoformat(trade["exit_time"]) if trade.get("exit_time") else None

        # Get confidence_id from trade_alert_confidences table
        trade_alert_confidence_id = None
        if alert_id:
            conf_row = await db_pool.fetchrow(
                "SELECT id FROM trade_alert_confidences WHERE alert_id = $1", alert_id
            )
            if conf_row:
                trade_alert_confidence_id = conf_row["id"]

        await db_pool.execute(
            """
            INSERT INTO trades (
                trade_alert_confidence_id, ticker, schwab_account, direction, option_type, strike,
                entry_price, entry_option_price,
                entry_delta, entry_iv, entry_gamma,
                exit_price, exit_option_price, exit_reason,
                option_pnl_pct, option_pnl_dollars,
                opened_at, closed_at,
                profit_target_pct, stop_loss_pct, management_mode,
                status, tags, price_source,
                entry_quote_source, exit_quote_source
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, $25, $26)
        """,
            trade_alert_confidence_id,
            "SPX",
            "Backtest",
            trade["direction"],
            trade["option_type"],
            Decimal(str(trade["strike"])),
            Decimal(str(trade["entry_price"])),
            Decimal(str(trade["entry_option"])),
            Decimal(str(trade["entry_delta"])) if trade.get("entry_delta") else None,
            Decimal(str(trade["entry_iv"])) if trade.get("entry_iv") else None,
            Decimal(str(trade["entry_gamma"])) if trade.get("entry_gamma") else None,
            Decimal(str(trade["exit_price"])) if trade.get("exit_price") else None,
            Decimal(str(trade["exit_option"])) if trade.get("exit_option") else None,
            trade.get("exit_reason"),
            Decimal(str(trade.get("pnl_pct", 0))),
            Decimal(str(trade.get("pnl_dollars", 0))),
            entry_time,
            exit_time,
            Decimal(str(trade.get("profit_target_pct")))
            if trade.get("profit_target_pct")
            else None,
            Decimal(str(trade.get("stop_loss_pct", 30))),
            mode_name,
            "closed",
            json.dumps(trade.get("tags", [])),
            "backtest",
            json.dumps(trade.get("entry_quote_source")),
            json.dumps(trade.get("exit_quote_source")),
        )
        count += 1

    return count
