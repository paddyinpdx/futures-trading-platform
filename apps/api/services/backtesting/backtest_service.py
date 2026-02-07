"""
Backtester Service - Event-Driven Historical Simulation

===============================================================================
ARCHITECTURAL PRINCIPLES
===============================================================================

1. EVENT-DRIVEN, NOT PROCEDURAL

   The backtester MUST publish events, it MUST NOT call trading engine methods
   directly. This ensures live and backtest code paths are identical.

   WRONG: await trading_engine.process_trade_alert(...)
   RIGHT: await alert_service.publish_historical_alert(...)
          # Subscribers handle everything from there

2. BACKTESTER KNOWS NOTHING ABOUT TRADING LOGIC

   The backtester should not know:
   - How alerts are qualified
   - How exits are checked
   - What triggers breakeven/trailing/EMA exits

   It only knows how to replay historical events in chronological order.

3. SINGLE SOURCE OF TRUTH

   All trading logic lives in subscribers:
   - AlertQualifierSubscriber: qualification
   - TradeOpeningSubscriber: trade entry
   - TradeMonitoringSubscriber: exits

   Changes to these subscribers automatically apply to both live and backtest.

4. INTERLEAVING IS NECESSARY

   Events must be processed in chronological order. The backtester creates
   an interleaved timeline of prices and alerts, then publishes them in order.
   But it doesn't know what each event DOES - that's the subscribers' job.

5. IMPORT BOUNDARY

   The backtester MUST NOT import from services.trading. This is enforced
   by import-linter. If you need trading functionality, it should be
   exposed through the event system.

===============================================================================
EVENT-DRIVEN FLOW
===============================================================================

1. Create backtest_run record (stores profile config_snapshot)
2. Load historical data (alerts, prices)
3. Create interleaved timeline
4. Subscribe to TradeClosedEvent to collect results
5. For each event in timeline:
   - Alert: publish TradeAlertStoredEvent with backtest_run_id
   - Price: publish PriceUpdatedEvent with backtest_run_id
6. Results collected via subscription
7. Return results

The backtest_run_id on events tells subscribers to:
- Look up profile from backtest_runs table (not active profile)
- Tag trades with the run ID (for result collection)

===============================================================================
WHY THIS MATTERS
===============================================================================

On 2026-01-05, a bug was discovered where EMA exits worked for PUT trades but
not CALL trades in backtesting. The root cause: the backtester had ~500 lines
of duplicated trade management logic that diverged from the live services.

On 2026-01-23, a bug was discovered where the backtester was overwriting
alert tickers with position tickers before calling the trading engine.
This caused (source, ticker) validation to fail silently.

The root cause of both: the backtester was constructing data for the trading
engine, creating divergent code paths from live trading. With event-driven
design, the backtester just publishes events and lets the same subscribers
that handle live alerts process them.

See: plans/backtester-event-driven.md for the full design.
===============================================================================
"""

from datetime import date, datetime, time as dt_time, timedelta
from typing import TYPE_CHECKING, Union
from uuid import UUID

import pytz

if TYPE_CHECKING:
    import asyncpg

    from schemas.backtest import BacktestRunConfig


from domain.types import (
    BacktestParamsDict,
    JsonValue,
    SystemConfigDict,
    TradeAlertForBacktest,
    TradingEngineProtocol,
)

import time

from context import load_time_context
from events import PriceUpdatedEvent, get_event_bus
from services.alerts import TradeAlertService
from services.data_availability import get_backtest_trade_alerts
from services.trading.trade_logger import (
    disable_batch_mode,
    enable_batch_mode,
    flush_batch,
    get_batch_size,
)
from utils.instruments import get_futures_multiplier, get_instrument_type
from utils.logger import log_debug, log_info, log_warning


# =============================================================================
# Backtest Timing Instrumentation
# =============================================================================


class BacktestTimer:
    """Simple timing instrumentation for backtest performance analysis."""

    def __init__(self) -> None:
        self.timings: dict[str, float] = {}
        self.counts: dict[str, int] = {}
        self._starts: dict[str, float] = {}

    def start(self, name: str) -> None:
        """Start timing a section."""
        self._starts[name] = time.perf_counter()

    def stop(self, name: str) -> None:
        """Stop timing and accumulate."""
        if name in self._starts:
            elapsed = time.perf_counter() - self._starts[name]
            self.timings[name] = self.timings.get(name, 0) + elapsed
            self.counts[name] = self.counts.get(name, 0) + 1
            del self._starts[name]

    def log_summary(self, date_str: str) -> None:
        """Log timing summary with [TIMING] prefix for easy filtering."""
        total = self.timings.get("total", 0)
        log_info(f"[TIMING] ======== BACKTEST {date_str} ========")
        log_info(f"[TIMING] TOTAL: {total:.2f}s")

        # Sort by time descending
        sorted_timings = sorted(
            [(k, v) for k, v in self.timings.items() if k != "total"],
            key=lambda x: x[1],
            reverse=True,
        )

        for name, elapsed in sorted_timings:
            count = self.counts.get(name, 1)
            pct = (elapsed / total * 100) if total > 0 else 0
            avg_ms = (elapsed / count * 1000) if count > 0 else 0
            log_info(
                f"[TIMING] {name}: {elapsed:.2f}s ({pct:.1f}%) | {count} calls | {avg_ms:.2f}ms/call"
            )


# Constants for backtest
BACKTEST_ACCOUNT = "Backtest"

# Track cancelled backtest run IDs for graceful cancellation
_cancelled_runs: set[str] = set()

# Track number of active backtests (used to suppress TTS during backtests)
_active_backtest_count: int = 0


def is_backtest_running() -> bool:
    """Check if any backtest is currently running."""
    return _active_backtest_count > 0


def _increment_backtest_count() -> None:
    """Increment the active backtest counter."""
    global _active_backtest_count
    _active_backtest_count += 1


def _decrement_backtest_count() -> None:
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


def _extract_confidence_from_message(message: str) -> int | None:
    """Extract raw_score from alert message (pipe-delimited format only)."""
    if not message or "|" not in message:
        return None

    parts = message.split("|")
    source = parts[0].upper() if parts else ""

    # REV format: REV|TICKER|DIRECTION|PATTERN|RAW_SCORE|PRICE
    if source in ("REV", "REVM") and len(parts) >= 6:
        try:
            return int(parts[4])
        except (ValueError, TypeError):
            return None

    # MAC format: MAC|TICKER|DIRECTION|PATTERN|PRICE (no raw_score)
    if source == "MAC":
        return 100  # MAC alerts always use 100

    # FVGREV format: FVGREV|TICKER|DIRECTION|ENTRY|REASON|EXTREME|ZONE_LOW|ZONE_HIGH (no raw_score in message)
    if source == "FVGREV":
        return 100  # FVGREV alerts always use 100 (high probability setups)

    return None


def _create_event_stream(
    prices: list[tuple[datetime, float]],
    alerts: list[TradeAlertForBacktest],
    tz: pytz.BaseTzInfo,
) -> list[tuple[datetime, str, Union[float, TradeAlertForBacktest]]]:
    """
    Simple generator that yields events in chronological order.

    Args:
        prices: List of (timestamp, price) tuples
        alerts: List of alert dicts with 'timestamp' field
        tz: Timezone for localization

    Returns:
        List of (timestamp, event_type, data) tuples sorted by timestamp
    """

    # Convert to unified format with timezone
    def ensure_tz(ts: datetime) -> datetime:
        return tz.localize(ts) if ts.tzinfo is None else ts

    price_events: list[tuple[datetime, str, Union[float, TradeAlertForBacktest]]] = [
        (ensure_tz(ts), "price", price) for ts, price in prices
    ]
    alert_events: list[tuple[datetime, str, Union[float, TradeAlertForBacktest]]] = [
        (ensure_tz(a["timestamp"]), "alert", a) for a in alerts
    ]

    # Merge and sort by timestamp
    all_events: list[tuple[datetime, str, Union[float, TradeAlertForBacktest]]] = (
        price_events + alert_events
    )
    all_events.sort(key=lambda e: e[0])

    return all_events


async def run_backtest(
    run_config: "BacktestRunConfig",
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    trading_engine: TradingEngineProtocol,
    config: SystemConfigDict,
) -> dict[str, JsonValue]:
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
    run_config: "BacktestRunConfig",
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    trading_engine: TradingEngineProtocol,
    config: SystemConfigDict,
) -> dict[str, JsonValue]:
    """Internal implementation of run_backtest.

    Handles both single-day and multi-day backtests uniformly.
    A single-day backtest is just a date range where start == end.
    """
    # Build list of dates to test (works for both single and multi-day)
    dates_to_test = []
    current = run_config.date_start
    while current <= run_config.date_end:
        dates_to_test.append(current)
        current += timedelta(days=1)

    # Convert to legacy params format
    # TODO: Refactor _run_single_day_impl to use BacktestRunConfig directly
    params = _config_to_params(run_config)

    # Prime config cache + enable event bus fast path for backtest
    # Lazy import to avoid circular: backtest_service → subscribers → tts_service → backtesting
    from repositories.trades import disable_backtest_trade_cache, enable_backtest_trade_cache
    from subscribers.alert_subscriber import cache_backtest_config, clear_backtest_config_cache

    backtest_run_id = str(run_config.backtest_run_id) if run_config.backtest_run_id else None
    if backtest_run_id and run_config.config_settings:
        cache_backtest_config(backtest_run_id, run_config.config_settings)
    event_bus = get_event_bus()
    event_bus.set_backtest_mode(True)
    enable_backtest_trade_cache()

    try:
        # Run each date
        dates_processed = []
        for test_date in dates_to_test:
            # Modify params in place - it's created fresh from _config_to_params
            params["date"] = test_date.isoformat()

            result = await _run_single_day_impl(params, db_pool, trading_engine, config)

            if "error" not in result:
                dates_processed.append(test_date.isoformat())

        if not dates_processed:
            return {"error": "No dates successfully processed"}

        # Return minimal info - all stats come from /trades/stats endpoint
        return {"status": "completed"}
    finally:
        disable_backtest_trade_cache()
        event_bus.set_backtest_mode(False)
        if backtest_run_id:
            clear_backtest_config_cache(backtest_run_id)


def _config_to_params(run_config: "BacktestRunConfig") -> BacktestParamsDict:
    """Convert BacktestRunConfig to legacy params dict.

    This is a temporary bridge until _run_single_day_impl is refactored
    to use BacktestRunConfig directly.
    """
    params: BacktestParamsDict = {
        "date": run_config.date_start.isoformat(),
        "ticker": run_config.position.ticker,
        "quantity": run_config.position.quantity,
        "profile_name": run_config.profile_name,
        "position_config": {
            "ticker": run_config.position.ticker,
            "quantity": run_config.position.quantity,
        },
        "trade_alert_qualification": run_config.qualification,
        "skip_qualification": run_config.skip_qualification,
    }

    if run_config.backtest_run_id:
        params["backtest_run_id"] = str(run_config.backtest_run_id)

    return params


async def _run_single_day_impl(
    params: BacktestParamsDict,
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    trading_engine: TradingEngineProtocol,
    config: SystemConfigDict,
) -> dict[str, JsonValue]:
    """Run backtest for a single day."""
    from repositories.trades import has_open_or_pending_trades

    date_str = params.get("date", date.today().isoformat())
    try:
        backtest_date = date.fromisoformat(date_str)
    except ValueError:
        return {"error": f"Invalid date format: {date_str}"}

    tz = trading_engine.tz

    # =======================================================================
    # INSTRUMENT MAPPING: Determine signal source and trade ticker
    # Allows trading MES1 futures using SPX signals (same family)
    # =======================================================================
    trade_ticker = params.get("ticker")
    if not trade_ticker:
        raise ValueError("Backtest params missing required 'ticker' field")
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

    # Initialize timing instrumentation
    timer = BacktestTimer()
    timer.start("total")

    # Load trade alerts from database via data_availability service
    # This handles building usable pairs and fetching alerts
    timer.start("load_alerts")
    raw_trade_alerts = await get_backtest_trade_alerts(
        db_pool=db_pool,
        backtest_date=backtest_date,
        tz=tz,
    )

    # Resolve confidence from stored value or parse from message
    trade_alerts: list[TradeAlertForBacktest] = []
    for row in raw_trade_alerts:
        stored_conf = row.get("stored_confidence")
        if stored_conf is not None:
            resolved_confidence = stored_conf
        else:
            tv_message = row.get("tv_alert_message")
            parsed_conf = _extract_confidence_from_message(tv_message) if tv_message else None
            resolved_confidence = parsed_conf if parsed_conf else 50
        # Create new TypedDict with confidence field added
        trade_alert: TradeAlertForBacktest = {**row, "confidence": resolved_confidence}
        trade_alerts.append(trade_alert)
    timer.stop("load_alerts")

    # =======================================================================
    # LOAD SIMULATION CONTEXT
    # Uses TimeContext for time-aware historical data lookups.
    # All data (prices, levels, zones) comes from the same ticker (position.ticker).
    # The DA checker handles backfilling from ThetaData if data is missing.
    # =======================================================================
    timer.start("load_time_context")
    time_context = await load_time_context(
        db_pool,
        backtest_date,
        ticker=trade_ticker,
        tz=tz,
    )
    timer.stop("load_time_context")

    if not time_context.prices:
        return {"error": f"No price data for {trade_ticker} on {date_str}"}

    # Price timeline for interleaved processing
    price_timeline = time_context.prices  # List of (timestamp, price) tuples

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

    # Simulation state

    # =======================================================================
    # CREATE INTERLEAVED TIMELINE
    # Merges trade alerts and prices into chronological order so exits are checked
    # BEFORE new trade alerts are processed. This is critical because:
    # - Price updates may trigger EMA exits
    # - If we process all trade alerts first, trades hit max_open and alerts are skipped
    # - But if prices are interleaved, EMA exits free up slots for new trades
    # =======================================================================
    timer.start("create_event_stream")
    event_stream = _create_event_stream(price_timeline, trade_alerts, tz)
    timer.stop("create_event_stream")
    log_debug(f"Created event stream with {len(event_stream)} events")

    # Track which trade alerts have been processed (to avoid duplicate processing)
    processed_alert_ids = set()

    # =======================================================================
    # BACKTEST OPTIMIZATION: Track state to skip unnecessary price events
    # - Skip price events before first trade alert (nothing to monitor)
    # - Skip price events when no trades are open (nothing to monitor)
    # This dramatically reduces DB queries during backtests.
    # =======================================================================
    first_alert_ts = None
    if trade_alerts:
        # Find earliest alert timestamp
        def _localize_ts(ts: datetime) -> datetime:
            return tz.localize(ts) if ts.tzinfo is None else ts

        first_alert_ts = min(_localize_ts(a["timestamp"]) for a in trade_alerts)
        log_debug(f"First trade alert at {first_alert_ts}, skipping earlier price events")

    # Track whether we've started processing alerts
    # (used to skip price events before first alert - nothing to monitor yet)
    has_processed_alerts = False

    # Track last processed price timestamp for downsampling
    # Price data may be at 1-second intervals (Databento) but we only need 5-second checks
    last_price_ts: datetime | None = None
    PRICE_SAMPLE_INTERVAL = timedelta(seconds=5)
    price_events_skipped = 0

    # =======================================================================
    # PROCESS EVENT STREAM
    # For each event (alert or price), process in chronological order.
    # Trading engine handles all logic - backtester just replays events.
    # =======================================================================
    backtest_run_id = params.get("backtest_run_id")
    cancelled = False

    # Enable batch mode for trade logs (reduces DB writes ~10x)
    enable_batch_mode()

    try:
        for event_ts, event_type, event_data in event_stream:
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
            # PRICE EVENT: Publish PriceUpdatedEvent (event-driven architecture)
            # Subscribers handle all trade logic: exits, breakeven, trailing, EMA
            # ===================================================================
            if event_type == "price":
                # OPTIMIZATION: Skip price events before first trade alert
                # No trades can exist yet, so nothing to monitor
                if first_alert_ts and ts_tz < first_alert_ts:
                    continue

                # OPTIMIZATION: Skip price events until we've processed at least one alert
                if not has_processed_alerts:
                    continue

                # OPTIMIZATION: Skip price events when no trades are open or pending
                # Nothing to monitor — this skips 30-50% of price events in typical days
                if not has_open_or_pending_trades():
                    price_events_skipped += 1
                    last_price_ts = ts_tz  # Maintain downsampling grid alignment
                    continue

                # OPTIMIZATION: Downsample price events to 5-second intervals
                # Databento data is 1-second, but we don't need that granularity
                if last_price_ts is not None:
                    time_diff = ts_tz - last_price_ts
                    if time_diff < PRICE_SAMPLE_INTERVAL:
                        price_events_skipped += 1
                        continue
                last_price_ts = ts_tz

                # Narrow type: event_type == "price" means event_data is float
                assert isinstance(event_data, (int, float))
                price = event_data
                time_context.current_time = ts_tz

                # Publish price event - TradeMonitoringSubscriber handles exits
                timer.start("price_event")
                await get_event_bus().publish(
                    "PriceUpdatedEvent",
                    PriceUpdatedEvent(
                        ticker=trade_ticker,
                        price=price,
                        timestamp=ts_tz,
                        time_context=time_context,
                        account_name=BACKTEST_ACCOUNT,
                        backtest_run_id=backtest_run_id,
                    ),
                )
                timer.stop("price_event")

                continue  # Done with price event

            # ===================================================================
            # TRADE ALERT EVENT: Publish TradeAlertStoredEvent (event-driven)
            # AlertQualifierSubscriber handles qualification
            # TradeOpeningSubscriber handles trade opening
            # ===================================================================
            # Narrow type: not a price event means event_data is TradeAlertForBacktest (dict)
            assert isinstance(event_data, dict)
            trade_alert = event_data
            trade_alert_id = trade_alert.get("id")

            # Skip if no ID or already processed
            if not trade_alert_id:
                log_warning(f"Trade alert missing ID, skipping: {trade_alert}")
                continue
            alert_uuid = trade_alert_id  # Narrowed by if check above
            if alert_uuid in processed_alert_ids:
                continue
            processed_alert_ids.add(alert_uuid)

            alert_time = ts_tz

            if current_time >= trading_engine.market_close:
                continue

            # Update time context for this alert
            time_context.current_time = alert_time

            # Publish historical alert - subscribers handle qualification and trade opening
            # This is the same path as live trading, ensuring identical code paths
            timer.start("alert_event")
            alert_service = TradeAlertService(db_pool)
            skip_qual = bool(params.get("skip_qualification", False))
            published = await alert_service.publish_historical_alert(
                alert_id=alert_uuid,
                time_context=time_context,
                backtest_run_id=backtest_run_id or "",
                skip_qualification=skip_qual,
            )
            timer.stop("alert_event")

            if not published:
                log_warning(f"Failed to publish alert {trade_alert_id}")

            # Mark that we've processed alerts - price events can now be monitored
            has_processed_alerts = True

            # Note: Qualification results and skipped alerts now collected from DB at end
            # This simplifies the backtester - it just publishes events and collects results

        # ===================================================================
        # GUARANTEED EOD CLOSE
        # Inject a synthetic PriceUpdatedEvent at eod_exit_time so the
        # TradeMonitoringService EOD logic fires even if the last real
        # price tick arrived a few seconds early. Idempotent: if no
        # trades are open, check_exits is a no-op.
        # ===================================================================
        if has_processed_alerts and price_timeline and not cancelled:
            last_price = price_timeline[-1][1]
            mc = trading_engine.market_close
            eod_minute = mc.minute - 1
            eod_hour = mc.hour
            if eod_minute < 0:
                eod_minute = 59
                eod_hour -= 1
            eod_exit_time = dt_time(eod_hour, eod_minute)
            eod_dt = tz.localize(datetime.combine(backtest_date, eod_exit_time))
            time_context.current_time = eod_dt
            timer.start("eod_close")
            await get_event_bus().publish(
                "PriceUpdatedEvent",
                PriceUpdatedEvent(
                    ticker=trade_ticker,
                    price=last_price,
                    timestamp=eod_dt,
                    time_context=time_context,
                    account_name=BACKTEST_ACCOUNT,
                    backtest_run_id=backtest_run_id,
                ),
            )
            timer.stop("eod_close")

            # ===============================================================
            # SAFETY NET: Force-close any trades still open after EOD event
            # This handles cases where the event-driven close failed silently
            # (e.g., exception swallowed by event bus). Without this, trades
            # leak into the next day in multi-day backtests.
            # ===============================================================
            if backtest_run_id:
                run_uuid = (
                    UUID(backtest_run_id) if isinstance(backtest_run_id, str) else backtest_run_id
                )
                timer.start("eod_safety_net")
                still_open = await trading_engine.get_open_trades_by_run_id(run_uuid)
                if still_open:
                    log_warning(
                        f"Safety net: {len(still_open)} trades still open after EOD close event"
                    )
                    for trade in still_open:
                        await trading_engine.close_trade(
                            trade["id"], last_price, "eod_close", time_context=time_context
                        )
                timer.stop("eod_safety_net")

    finally:
        # =======================================================================
        # CLEANUP: Flush batched trade logs and disable batch mode
        # =======================================================================
        timer.start("flush_logs")
        if get_batch_size() > 0:
            flushed = await flush_batch(db_pool)
            log_debug(f"Flushed {flushed} batched trade logs")
        disable_batch_mode()
        timer.stop("flush_logs")

    # =======================================================================
    # HANDLE CANCELLATION
    # If cancelled, clean up and return early with partial results
    # =======================================================================
    if cancelled:
        if backtest_run_id:
            clear_cancelled(backtest_run_id)
        timer.stop("total")
        timer.log_summary(date_str)
        return {
            "status": "cancelled",
            "date": date_str,
        }

    # Clean up cancellation tracking
    if backtest_run_id:
        clear_cancelled(backtest_run_id)

    # =======================================================================
    # LOG TIMING AND RETURN
    # =======================================================================
    timer.stop("total")
    timer.log_summary(date_str)
    log_info(f"[TIMING] price_events_skipped: {price_events_skipped}")

    return {
        "status": "completed",
        "date": date_str,
    }


# NOTE: _persist_confidences and _persist_trades functions removed
# Trades and confidences are now created via TradeManager during replay
# This ensures proper linkage with alerts (mark_alert_traded) and consistent data
