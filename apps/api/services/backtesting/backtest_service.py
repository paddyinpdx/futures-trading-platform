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
   - What triggers stop/take-profit/EMA exits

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

import asyncio
import json
import multiprocessing as mp
from decimal import Decimal
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, time as dt_time, timedelta
from typing import TYPE_CHECKING, Union, cast
from uuid import UUID

import pytz

from constants.market import PT_TZ

if TYPE_CHECKING:
    import asyncpg

    from schemas.backtest import BacktestRunConfig
    from schemas.trading_profiles import ProfileSettings


from domain.types import (
    BacktestParamsDict,
    JsonValue,
    SystemConfigDict,
    TradeAlertForBacktest,
    TradeExitRow,
    TradeRow,
    TradeRowWithContext,
    TradingEngineProtocol,
)

import time

from context import load_time_context
from events import PriceUpdatedEvent, get_event_bus
from services.alerts import TradeAlertService
from services.data_availability import check_day_from_pool, get_backtest_trade_alerts
from services.historical_prices import (
    PriceGap,
    _bucket_timestamp,
    _calculate_expected_timestamps,
    _identify_gaps,
)
from utils.instruments import (
    get_contract_multiplier,
    get_futures_multiplier,
    get_instrument_type,
    get_trade_pnl_dollars as _get_trade_pnl_dollars,
    is_futures_ticker,
    is_market_open,
)
from utils.logger import log_debug, log_info, log_warning
from utils.stats import (
    calc_points_for_trade,
    compute_aggregate_equity_metrics,
    compute_equity_snapshot,
    compute_equity_metrics,
    compute_full_trade_stats,
)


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

    def log_summary(self, date_str: str, bt_short_id: str = "") -> None:
        """Log end-of-day summary with elapsed time."""
        total = self.timings.get("total", 0)
        log_info(
            f"======================== BACKTEST {date_str} Ended ({total:.1f}s) [{bt_short_id}] ========================"
        )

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
            log_debug(
                f"  {name}: {elapsed:.2f}s ({pct:.1f}%) | {count} calls | {avg_ms:.2f}ms/call"
            )


# Constants for backtest
BACKTEST_ACCOUNT = "Backtest"

# =============================================================================
# Process Pool for Parallel Backtests
# =============================================================================
# Each backtest runs in a separate OS process via ProcessPoolExecutor.
# This provides natural isolation of all module-level globals (trade cache,
# event bus, profile config override, etc.) — zero changes to trading logic.
#
# The 'spawn' start method ensures workers start with a clean Python interpreter
# (no inherited event loop, file descriptors, or asyncio state from the parent).
# =============================================================================

MAX_BACKTEST_WORKERS = 4

# Lazy-initialized to avoid creating subprocesses at import time
_executor: ProcessPoolExecutor | None = None


def _get_executor() -> ProcessPoolExecutor:
    """Get or create the process pool executor (lazy singleton)."""
    global _executor
    if _executor is None:
        _executor = ProcessPoolExecutor(
            max_workers=MAX_BACKTEST_WORKERS,
            mp_context=mp.get_context("spawn"),
        )
    return _executor


# Track cancelled backtest run IDs for graceful cancellation (in-process)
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

    The in-process set is kept for same-process compatibility.
    Cross-process cancellation is handled by the cancel endpoint
    updating the DB record status to 'cancelled'.

    Args:
        run_id: The backtest run ID to cancel

    Returns:
        True if cancellation was registered
    """
    _cancelled_runs.add(run_id)
    log_info(f"Backtest run {run_id} marked for cancellation")
    return True


def is_cancelled(run_id: str) -> bool:
    """Check if a backtest run has been cancelled (in-process check only)."""
    return run_id in _cancelled_runs


def clear_cancelled(run_id: str) -> None:
    """Remove a run from the cancelled set (cleanup after completion)."""
    _cancelled_runs.discard(run_id)


async def _check_cancelled_in_db(db_pool: "asyncpg.Pool[asyncpg.Record]", run_id: str) -> bool:
    """Check if a backtest run has been cancelled via the database.

    Used for cross-process cancellation: the cancel endpoint updates the DB,
    and worker processes poll this between days.
    """
    status = await db_pool.fetchval(
        "SELECT status FROM backtest_runs WHERE id = $1",
        UUID(run_id) if isinstance(run_id, str) else run_id,
    )
    return bool(status == "cancelled")


# NOTE: _cleanup_backtest_data has been removed.
# With backtest run isolation (backtest_run_id on trade_alert_qualifications),
# each run creates its own qualification and trade records. No cleanup needed.
# Previous runs are preserved for historical comparison.
# See: plans/qualification-simplification.md Part D


def _format_settings_summary(settings: "ProfileSettings") -> str:
    """Format key profile settings as a compact one-liner for log output."""
    mgmt = settings.management
    sl = mgmt.exit_settings.stop_loss.initial if mgmt.exit_settings.stop_loss else None
    sl_str = f"{sl:.0f}pts" if sl is not None else "off"
    eth = "yes" if mgmt.allow_opening_trades_during_extended_hours else "no"
    eod = "yes" if mgmt.close_trades_at_end_of_rth else "no"
    dll = f"${mgmt.daily_loss_limit:.0f}" if mgmt.daily_loss_limit is not None else "off"

    qty = settings.position.quantity
    max_rth = settings.management.max_open_contracts_rth
    max_on = settings.management.max_open_contracts_overnight
    max_str = f"{max_rth}" + (f"/{max_on}on" if max_on else "")

    # Enabled alert types with window counts
    alert_types = settings.qualification.alert_types
    type_parts = []
    for name in ("rev", "mac", "orb", "fvgrev", "fvgmo"):
        cfg = getattr(alert_types, name, None)
        if cfg and cfg.enabled:
            wc = sum(1 for w in cfg.allowed_windows if w.enabled)
            type_parts.append(f"{name.upper()}: {wc}w")

    return f"SL: {sl_str} | ETH: {eth} | EOD close: {eod} | DLL: {dll} | Qty: {qty} | Max Contracts: {max_str} | {' '.join(type_parts)}"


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
    Run a backtest in a separate worker process.

    Each backtest runs in its own OS process via ProcessPoolExecutor, providing
    natural isolation of all module-level globals (trade cache, event bus,
    profile config). Up to MAX_BACKTEST_WORKERS backtests can run in parallel.

    Args:
        run_config: Validated backtest configuration from router
        db_pool: Database connection pool (unused — worker creates its own)
        trading_engine: Trading engine instance (unused — worker creates its own)
        config: Global system config (unused — worker loads from DB)

    Returns:
        Dict with backtest results including trades, win_rate, total_pnl, etc.
    """
    from services.backtesting.worker import backtest_worker

    if _active_backtest_count >= MAX_BACKTEST_WORKERS:
        return {"error": "All backtest workers are busy. Try again shortly."}

    _increment_backtest_count()
    try:
        loop = asyncio.get_running_loop()
        verbose = _active_backtest_count == 1  # Solo run = verbose stdout

        result_json = await loop.run_in_executor(
            _get_executor(),
            backtest_worker,
            run_config.model_dump_json(),
            verbose,
        )
        return cast(dict[str, JsonValue], json.loads(result_json))
    except Exception as e:
        from utils.logger import log_error

        log_error(f"Backtest worker failed: {e}")
        return {"error": f"Backtest worker failed: {e}"}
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
    # Build list of dates to test — only trading days (skip weekends/holidays)
    from utils.instruments import get_trading_days

    include_ext = False
    if run_config.config_settings:
        include_ext = (
            run_config.config_settings.management.allow_opening_trades_during_extended_hours
        )
    dates_to_test = get_trading_days(
        run_config.date_start,
        run_config.date_end,
        run_config.position.ticker,
        include_extended=include_ext,
    )

    # Convert to legacy params format
    # TODO: Refactor _run_single_day_impl to use BacktestRunConfig directly
    params = _config_to_params(run_config)

    # Prime config override + enable event bus fast path for backtest
    # Lazy import to avoid circular: backtest_service → subscribers → tts_service → backtesting
    from repositories.trades import (
        disable_backtest_trade_cache,
        enable_backtest_trade_cache,
    )
    from services.profile_config import get_profile_config_service
    from subscribers.alert_subscriber import (
        disable_qual_batch_mode,
        enable_qual_batch_mode,
    )

    backtest_run_id = str(run_config.backtest_run_id) if run_config.backtest_run_id else None
    if run_config.config_settings:
        pcs = get_profile_config_service()
        if pcs:
            pcs.set_backtest_override(run_config.config_settings)
    event_bus = get_event_bus()
    event_bus.set_backtest_mode(True)
    enable_backtest_trade_cache()
    enable_qual_batch_mode()

    from services.trading.trade_logger import enable_batch_mode

    enable_batch_mode()

    date_range_str = (
        f"{run_config.date_start} to {run_config.date_end}"
        if run_config.date_start != run_config.date_end
        else str(run_config.date_start)
    )
    log_info(
        f"@@@@@@@@ BACKTEST RUN Starting | {date_range_str} "
        f"| profile={run_config.profile_name} | ticker={run_config.position.ticker} @@@@@@@@"
    )
    if run_config.config_settings:
        log_info(f"{_format_settings_summary(run_config.config_settings)}")
    run_start_time = time.perf_counter()

    try:
        # Validate backfill data alignment before running
        from services.backtesting.backfill_validator import validate_backfill_for_backtest

        backfill_warnings = await validate_backfill_for_backtest(
            db_pool,
            run_config.position.ticker,
            run_config.date_start,
            run_config.date_end,
        )
        if backfill_warnings:
            log_warning(
                f"Backfill warnings for backtest {run_config.date_start} to {run_config.date_end}: "
                f"{'; '.join(backfill_warnings)}"
            )

        # Run each date
        dates_processed = []
        all_price_coverage: list[dict[str, JsonValue]] = []
        all_context_data: list[dict[str, JsonValue]] = []
        all_equity_metrics: dict[str, JsonValue] = {}
        # Load rollover schedule for skipping roll dates
        from repositories.contract_rollovers import ContractRolloverRepository

        _roll_repo = ContractRolloverRepository(db_pool)
        _roll_schedule = await _roll_repo.get_roll_schedule(run_config.position.ticker)

        # Determine where IBKR price coverage starts
        _ibkr_start_row = await db_pool.fetchval(
            "SELECT MIN(created_at::date) FROM prices WHERE ticker = $1 AND source = 'IBKR'",
            run_config.position.ticker,
        )
        _ibkr_start = cast(date, _ibkr_start_row) if _ibkr_start_row else date(9999, 1, 1)

        # Blackout dates (skip entirely) and force-close dates (EOD flatten).
        #
        # Databento-only range (.c.0): blackout roll date + expiry (price
        # discontinuity at expiry Friday). Force-close day before each.
        #
        # IBKR range: no blackout needed — contract switches cleanly at Sunday
        # session open. Force-close on the Friday before the roll Monday so
        # no positions carry across the weekend/roll boundary.
        _blackout_dates: set[date] = set()
        _force_close_dates: set[date] = set()
        for row in _roll_schedule:
            roll_dt = cast(date, row["roll_date"])
            expiry_dt = cast(date, row["expiration_date"])
            if roll_dt < _ibkr_start:
                # Databento .c.0 range: blackout both roll date and expiry
                _blackout_dates.add(roll_dt)
                _blackout_dates.add(expiry_dt)
            else:
                # IBKR range: force-close Friday before roll Monday (roll_date - 3 days)
                friday_before_roll = roll_dt - timedelta(days=3)
                _force_close_dates.add(friday_before_roll)

        for i, test_date in enumerate(dates_to_test):
            # Check cancellation between days (in-process set + DB for cross-process)
            if backtest_run_id and is_cancelled(backtest_run_id):
                log_info(f"Backtest {backtest_run_id} cancelled between days")
                break
            if backtest_run_id and await _check_cancelled_in_db(db_pool, backtest_run_id):
                log_info(f"Backtest {backtest_run_id} cancelled between days (DB)")
                break

            # Skip roll dates and expiry dates — price discontinuity between contracts.
            # Positions are force-closed at EOD on the day before.
            if test_date in _blackout_dates:
                log_info(f"Backtest: skipping {test_date} (contract rollover/expiry)")
                continue

            # Force EOD close before roll boundaries:
            # - Day before any blackout date (Databento range)
            # - Specific force-close dates (Friday before IBKR roll Monday)
            _original_eod_close = params.get("close_trades_at_end_of_rth", True)
            next_day_is_blackout = any(
                (test_date + timedelta(days=d)) in _blackout_dates for d in range(1, 4)
            )
            next_day_is_roll = next_day_is_blackout or test_date in _force_close_dates
            if next_day_is_roll:
                params["close_trades_at_end_of_rth"] = True
                if not _original_eod_close:
                    log_info(f"Backtest: forcing EOD close on {test_date} (pre-rollover)")

            # Modify params in place - it's created fresh from _config_to_params
            params["date"] = test_date.isoformat()

            result = await _run_single_day_impl(
                params,
                db_pool,
                trading_engine,
                config,
                is_last_day=(i == len(dates_to_test) - 1),
            )

            # Restore original EOD close setting after pre-rollover override
            if next_day_is_roll:
                params["close_trades_at_end_of_rth"] = _original_eod_close

            # Stop processing further days if this day was cancelled
            if result.get("status") == "cancelled":
                break

            if "error" not in result:
                dates_processed.append(test_date.isoformat())
                day_coverage = result.get("price_coverage")
                if isinstance(day_coverage, dict):
                    all_price_coverage.append(day_coverage)
                day_context = result.get("context_data")
                if isinstance(day_context, dict):
                    all_context_data.append(day_context)
                day_equity = result.get("equity_metrics")
                if isinstance(day_equity, dict):
                    all_equity_metrics[test_date.isoformat()] = cast(JsonValue, day_equity)

        if not dates_processed:
            return {"error": "No dates successfully processed"}

        # ===================================================================
        # COMPUTE STATS FROM CACHE (before flush)
        # The cache has all trade data — compute full stats now so the
        # response can include them inline, avoiding the /trades/stats fetch.
        # ===================================================================
        summary: dict[str, JsonValue] | None = None
        if backtest_run_id:
            from utils.qual_batch import get_qual_batch_snapshot
            from repositories.trades import TradeRepository, _bt_cache

            run_uuid = (
                UUID(backtest_run_id) if isinstance(backtest_run_id, str) else backtest_run_id
            )
            trade_repo = TradeRepository(db_pool)

            # Get ALL trades for this run from cache (open + closed)
            all_trades = await trade_repo.get_trades_by_run(["open", "closed"], run_uuid)

            # Get disqual breakdown from qual batch snapshot (before flush)
            disqual_entries = get_qual_batch_snapshot()
            disqual_breakdown: dict[str, JsonValue] | None = None
            disqual_per_day: dict[str, int] = {}
            if disqual_entries:
                from utils.stats import compute_disqual_breakdown

                disqual = compute_disqual_breakdown(disqual_entries)
                disqual_breakdown = cast(dict[str, JsonValue], disqual)
                disqual_per_day = disqual.get("per_day", {})

            # Build max_open lookup from all trades (including open) in cache
            from collections import defaultdict
            from utils.stats import compute_max_open_trades

            all_trades_by_opened_date: dict[str, list[TradeRowWithContext]] = defaultdict(list)
            if _bt_cache:
                for t in _bt_cache.values():
                    if str(t.get("backtest_run_id")) == backtest_run_id and t.get("status") in (
                        "open",
                        "closed",
                    ):
                        opened_at = t.get("opened_at")
                        if opened_at:
                            day_key = opened_at.astimezone(trading_engine.tz).strftime("%Y-%m-%d")
                            all_trades_by_opened_date[day_key].append(t)

            if all_trades:
                # Get exits from cache (zero DB)
                all_trade_ids = [t["id"] for t in all_trades]
                exits_by_trade = await trade_repo.get_exits_for_trades(all_trade_ids)

                # Compute per-day stats for daily_results
                # Bucket by opened_at (open trades have no closed_at)
                trades_by_date: dict[str, list[TradeRowWithContext]] = defaultdict(list)
                for t in all_trades:
                    opened_at = t.get("opened_at")
                    if opened_at:
                        day_key = opened_at.astimezone(trading_engine.tz).strftime("%Y-%m-%d")
                        trades_by_date[day_key].append(t)

                # Collect all day keys (union of trade days and disqual days)
                all_day_keys = sorted(set(trades_by_date.keys()) | set(disqual_per_day.keys()))

                daily_results_list: list[dict[str, JsonValue]] = []
                for day_str in all_day_keys:
                    day_trades = trades_by_date.get(day_str, [])
                    day_trade_ids = [t["id"] for t in day_trades]
                    day_trade_exits: dict[UUID, list[TradeExitRow]] = {
                        tid: exits_by_trade.get(tid, []) for tid in day_trade_ids
                    }
                    day_stats = compute_full_trade_stats(
                        day_trades, day_trade_exits, display_tz=trading_engine.tz
                    )
                    # Build trade summaries for this day
                    day_trade_summaries: list[dict[str, JsonValue]] = []
                    for t in day_trades:
                        day_trade_summaries.append(
                            {
                                "alert_source": t.get("alert_source", "Manual"),
                                "opened_at": (
                                    t["opened_at"].isoformat() if t.get("opened_at") else ""
                                ),
                                "pnl_dollars": round(_get_trade_pnl_dollars(t), 2),
                                "pnl_points": round(float(t.get("pnl_points") or 0), 2),
                            }
                        )
                    # Max concurrent open trades for this day
                    max_open = compute_max_open_trades(all_trades_by_opened_date.get(day_str, []))
                    daily_results_list.append(
                        cast(
                            dict[str, JsonValue],
                            {
                                "date": day_str,
                                **day_stats,
                                "disqual_count": disqual_per_day.get(day_str, 0),
                                "max_open": max_open,
                                "trade_summaries": day_trade_summaries,
                            },
                        )
                    )

                # Compute aggregate stats
                agg_stats = compute_full_trade_stats(
                    all_trades, exits_by_trade, display_tz=trading_engine.tz
                )

                summary = cast(
                    dict[str, JsonValue],
                    {
                        **agg_stats,
                        "daily_results": daily_results_list,
                    },
                )
                if disqual_breakdown:
                    summary["disqual_breakdown"] = cast(JsonValue, disqual_breakdown)

        # Compute cumulative equity metrics across all days
        if len(all_equity_metrics) > 1:
            # Filter to actual day entries (dicts with curve data)
            day_entries = {
                k: v for k, v in all_equity_metrics.items() if isinstance(v, dict) and "curve" in v
            }
            if day_entries:
                agg_metrics = compute_aggregate_equity_metrics(day_entries)

                # Aggregate circuit breaker info across days
                cb_days: list[str] = []
                for date_key, day_metrics in day_entries.items():
                    if isinstance(day_metrics, dict) and "circuit_breaker" in day_metrics:
                        cb = day_metrics["circuit_breaker"]
                        if isinstance(cb, dict) and cb.get("triggered"):
                            cb_days.append(date_key)
                all_equity_metrics["_aggregate"] = cast(JsonValue, agg_metrics)

                if cb_days:
                    agg = cast(dict[str, JsonValue], all_equity_metrics["_aggregate"])
                    agg["circuit_breaker_days"] = cast(JsonValue, cb_days)
                    agg["circuit_breaker_count"] = len(cb_days)

        # Log aggregated run results — read from summary (single source of truth)
        run_elapsed = time.perf_counter() - run_start_time
        bt_id_short = (backtest_run_id or "")[:8]
        _pnl_val = summary.get("total_pnl_dollars", 0) if summary else 0
        total_trade_pnl = float(_pnl_val) if isinstance(_pnl_val, (int, float)) else 0.0
        _pts_val = summary.get("total_points", 0) if summary else 0
        total_trade_points = float(_pts_val) if isinstance(_pts_val, (int, float)) else 0.0

        # Derive win days from daily_results
        daily_results = summary.get("daily_results", []) if summary else []
        if isinstance(daily_results, list):
            win_days = 0
            for dr in daily_results:
                if isinstance(dr, dict):
                    dr_pnl = dr.get("total_pnl_dollars", 0)
                    if isinstance(dr_pnl, (int, float)) and dr_pnl > 0:
                        win_days += 1
            win_rate = f"{win_days}/{len(daily_results)}"
        else:
            win_rate = "0/0"

        agg_equity = all_equity_metrics.get("_aggregate")
        if isinstance(agg_equity, dict):
            max_profit = agg_equity.get("max_profit", 0)
            max_dd = agg_equity.get("max_drawdown", 0)
            profile = run_config.profile_name
            cb_count = agg_equity.get("circuit_breaker_count", 0)
            cb_suffix = f" | CB: {cb_count}" if cb_count else ""
            log_info(
                f"@@@@@@@@@@@@@@ BACKTEST RUN Completed [{bt_id_short}] | {profile} | {len(dates_processed)} day(s) in {run_elapsed:.1f}s "
                f"| P&L: ${total_trade_pnl:,.2f} / {total_trade_points:+.1f}pts | Best Intraday P&L: ${max_profit} | Worst Intraday P&L: ${max_dd}"
                f"| Win days: {win_rate}{cb_suffix} @@@@@@@@@@@@@@"
            )
            if run_config.config_settings:
                log_info(f"{_format_settings_summary(run_config.config_settings)}")
        else:
            log_info(
                f"@@@@@@@@@@@@@@ BACKTEST RUN Completed [{bt_id_short}] | {len(dates_processed)} day(s) in {run_elapsed:.1f}s "
                f"| P&L: ${total_trade_pnl:,.2f} / {total_trade_points:+.1f}pts | Win days: {win_rate} @@@@@@@@@@@@@@"
            )

        # Strip final_pnl from stored equity metrics — it must never be used for P&L reporting.
        # Equity curves provide peak/drawdown only. Trade P&L comes from the trades table.
        for _key, metrics in all_equity_metrics.items():
            if isinstance(metrics, dict):
                metrics.pop("final_pnl", None)

        # Return results with inline summary stats (computed from cache before flush)
        final: dict[str, JsonValue] = {
            "status": "completed",
            "summary": cast(JsonValue, summary),
            "price_coverage": cast(JsonValue, all_price_coverage),
            "context_data": cast(JsonValue, all_context_data) if all_context_data else None,
            "equity_metrics": cast(JsonValue, all_equity_metrics) if all_equity_metrics else None,
        }
        if backfill_warnings:
            final["backfill_warnings"] = cast(JsonValue, backfill_warnings)
        return final
    finally:
        # Flush trades/quals to DB (uses COPY protocol for speed), then clean up
        from repositories.trades import flush_backtest_trades
        from subscribers.alert_subscriber import flush_qual_batch, get_qual_batch_size

        await flush_backtest_trades(db_pool)
        if get_qual_batch_size() > 0:
            await flush_qual_batch(db_pool)

        # Flush trade logs AFTER trades (foreign key dependency)
        from services.trading.trade_logger import disable_batch_mode, flush_batch, get_batch_size

        if get_batch_size() > 0:
            await flush_batch(db_pool)

        disable_backtest_trade_cache()
        disable_qual_batch_mode()
        disable_batch_mode()
        event_bus.set_backtest_mode(False)
        from context.time import clear_warmup_cache

        clear_warmup_cache()
        from services.trading._zone_health_tracker import _clear_trackers

        _clear_trackers()
        pcs = get_profile_config_service()
        if pcs:
            pcs.clear_backtest_override()


def _config_to_params(run_config: "BacktestRunConfig") -> BacktestParamsDict:
    """Convert BacktestRunConfig to legacy params dict.

    This is a temporary bridge until _run_single_day_impl is refactored
    to use BacktestRunConfig directly.
    """
    allow_opening_ext = False
    close_at_eod = True
    if run_config.config_settings:
        allow_opening_ext = (
            run_config.config_settings.management.allow_opening_trades_during_extended_hours
        )
        close_at_eod = run_config.config_settings.management.close_trades_at_end_of_rth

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
        "allow_opening_trades_during_extended_hours": allow_opening_ext,
        "close_trades_at_end_of_rth": close_at_eod,
    }

    if run_config.backtest_run_id:
        params["backtest_run_id"] = str(run_config.backtest_run_id)

    return params


async def _run_single_day_impl(
    params: BacktestParamsDict,
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    trading_engine: TradingEngineProtocol,
    config: SystemConfigDict,
    *,
    is_last_day: bool = True,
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
    # INSTRUMENT MAPPING: Determine alert source and trade ticker
    # Allows trading MES futures using SPX trade alerts (same family)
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

    allow_opening_trades_during_extended_hours = bool(
        params.get("allow_opening_trades_during_extended_hours", False)
    )
    close_trades_at_end_of_rth = bool(params.get("close_trades_at_end_of_rth", True))

    log_debug(
        f"Backtest: trading {trade_ticker} ({instrument_type})"
        + (f" [multiplier: ${futures_multiplier}/pt]" if futures_multiplier else "")
        + (" [ext hours opening]" if allow_opening_trades_during_extended_hours else "")
        + (" [no EOD close]" if not close_trades_at_end_of_rth else "")
    )

    # Initialize timing instrumentation
    timer = BacktestTimer()
    timer.start("total")
    bt_short_id = params.get("backtest_run_id", "")[:8]
    log_info(
        f"======================== BACKTEST {date_str} Starting [{bt_short_id}] ========================"
    )

    # Load trade alerts from database via data_availability service
    # This handles building usable pairs and fetching alerts
    timer.start("load_alerts")
    raw_trade_alerts = await get_backtest_trade_alerts(
        db_pool=db_pool,
        backtest_date=backtest_date,
        tz=tz,
    )

    trade_alerts: list[TradeAlertForBacktest] = list(raw_trade_alerts)
    timer.stop("load_alerts")

    # Adjust trade alert prices for contract rollover offset.
    # Trade alerts from TV are in whatever back-adjusted frame they were ingested in.
    # Apply the cumulative offset to align with the current frame (matching zones/levels
    # from the most recent CSV backfill, which are in TV's current frame).
    from context.time import _load_roll_offsets, _apply_rollover_offset_to_prices

    _alert_roll_offsets = await _load_roll_offsets(db_pool, trade_ticker)
    if _alert_roll_offsets and trade_alerts:
        alert_prices = [(a["timestamp"], float(a["price"])) for a in trade_alerts]
        adjusted_prices = _apply_rollover_offset_to_prices(alert_prices, _alert_roll_offsets)
        for i, alert in enumerate(trade_alerts):
            offset_applied = adjusted_prices[i][1] - alert_prices[i][1]
            if offset_applied == 0:
                continue
            alert["price"] = Decimal(str(round(adjusted_prices[i][1], 2)))
            # Adjust cancel_pending_price (stop reference) for rollover offset
            meta = alert.get("metadata")
            if isinstance(meta, str):
                meta = json.loads(meta)
            if isinstance(meta, dict):
                cpp = meta.get("cancel_pending_price")
                if cpp is not None:
                    meta["cancel_pending_price"] = round(
                        float(cast(float, cpp)) + offset_applied, 2
                    )
                alert["metadata"] = meta

    # Skip days with no trade alerts — no trades possible, so TimeContext,
    # event loop, and price coverage analysis are all wasted work.
    if not trade_alerts:
        log_info(f"No trade alerts for {date_str}, skipping")
        timer.stop("total")
        timer.log_summary(date_str, bt_short_id)
        return {
            "status": "completed",
            "date": date_str,
            "price_coverage": None,
            "context_data": None,
        }

    # =======================================================================
    # LOAD SIMULATION CONTEXT
    # Uses TimeContext for time-aware historical data lookups.
    # All data (prices, levels, zones) comes from the same ticker (position.ticker).
    # The DA checker handles backfilling from Databento if data is missing.
    # =======================================================================
    timer.start("load_time_context")
    time_context = await load_time_context(
        db_pool,
        backtest_date,
        ticker=trade_ticker,
        tz=tz,
    )
    timer.stop("load_time_context")

    # Context data quality check — same centralized mechanism as live health
    context_data: dict[str, JsonValue] | None = None
    try:
        first_price = time_context.prices[0][1] if time_context.prices else None
        day_check = await check_day_from_pool(
            db_pool, trade_ticker, backtest_date, current_price=first_price
        )
        context_data = day_check.serialize()
        if day_check.overall_status in ("error", "degraded"):
            log_warning(f"{day_check.format_log()}")
        else:
            log_info(f"{day_check.format_log()}")
    except Exception as e:
        log_warning(f"Context data check failed for {date_str}: {e}")

    if not time_context.prices:
        return {
            "error": f"No price data for {trade_ticker} on {date_str}",
            "context_data": context_data,
        }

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

    # =======================================================================
    # PRICE COVERAGE ANALYSIS
    # Analyze price coverage before the event loop. Uses the same bucketing
    # and gap detection as historical_prices.py. Reports a per-day summary
    # with coverage % and only significant gaps (>30s).
    # =======================================================================
    SIGNIFICANT_GAP_THRESHOLD = 6  # 6 points = 30 seconds at 5s granularity
    price_coverage: dict[str, JsonValue] = {}
    significant_gaps_raw: list[PriceGap] = []  # Raw gaps for trade overlap annotation
    if price_timeline:
        covered_buckets = {_bucket_timestamp(ts) for ts, _ in price_timeline}
        # Only check from first alert time (or market open if no alerts)
        first_alert_time = None
        if trade_alerts:
            earliest_ts = min(
                (tz.localize(a["timestamp"]) if a["timestamp"].tzinfo is None else a["timestamp"])
                for a in trade_alerts
            )
            first_alert_time = earliest_ts.astimezone(PT_TZ).time()
        expected = _calculate_expected_timestamps(
            backtest_date, first_alert_time, ticker=trade_ticker
        )
        all_gaps = _identify_gaps(expected, covered_buckets)

        expected_points = len(expected)
        total_missing = sum(g.missing_points for g in all_gaps)
        covered_points = expected_points - total_missing
        coverage_pct = (
            round(100 * covered_points / expected_points, 1) if expected_points else 100.0
        )

        # Split into significant (>30s) and minor gaps
        significant_gaps_raw = [
            g for g in all_gaps if g.missing_points >= SIGNIFICANT_GAP_THRESHOLD
        ]
        minor_gap_count = len(all_gaps) - len(significant_gaps_raw)
        minor_missing = total_missing - sum(g.missing_points for g in significant_gaps_raw)

        # Build the start/end time range that was checked
        check_start = expected[0].strftime("%H:%M") if expected else ""
        check_end = expected[-1].strftime("%H:%M") if expected else ""

        price_coverage = {
            "date": date_str,
            "expected_points": expected_points,
            "covered_points": covered_points,
            "coverage_pct": coverage_pct,
            "check_range": f"{check_start}–{check_end} PT",
            "significant_gaps": [
                {
                    "start": g.start.strftime("%H:%M:%S"),
                    "end": g.end.strftime("%H:%M:%S"),
                    "duration": f"{g.missing_points * 5}s",
                    "missing_points": g.missing_points,
                }
                for g in significant_gaps_raw
            ],
            "minor_gap_count": minor_gap_count,
            "minor_missing_points": minor_missing,
        }

        if total_missing > 0:
            log_debug(
                f"Price coverage for {date_str}: {coverage_pct}% "
                f"({covered_points}/{expected_points}), "
                f"{len(significant_gaps_raw)} significant gap(s), "
                f"{minor_gap_count} minor gap(s)"
            )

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
    has_open_carryover = False
    has_processed_alerts = False

    # Equity curve tracking — computed from trade cache during event loop
    equity_curve: list[list[float]] = []
    contract_multiplier = get_contract_multiplier(trade_ticker)
    # Day bounds for filtering trades (multi-day backtests share one cache)
    day_start_utc = tz.localize(datetime.combine(backtest_date, dt_time.min)).astimezone(pytz.utc)
    day_end_utc = tz.localize(
        datetime.combine(backtest_date + timedelta(days=1), dt_time.min)
    ).astimezone(pytz.utc)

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

    # When trades carry over (no EOD close), there may be open trades from
    # previous days. We must process price events from the start so their
    # exits (stop loss, take profit) can trigger.
    if not close_trades_at_end_of_rth and backtest_run_id:
        from repositories.trades import _bt_cache

        if _bt_cache:
            has_open_carryover = any(
                t.get("status") in ("open", "pending")
                and str(t.get("backtest_run_id")) == backtest_run_id
                for t in _bt_cache.values()
            )
            if has_open_carryover:
                has_processed_alerts = True

    # Batch trade logging is enabled/disabled in _run_backtest_impl (caller)

    # Equity curve tracking — cached between snapshots, recomputed only on cache changes
    _eq_last_gen = -1  # Force first computation
    _eq_realized = 0.0
    _eq_open_trades: list[TradeRow] = []
    _eq_day_trades: list[TradeRow] = []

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
            # When extended hours enabled for futures, use full Globex schedule;
            # otherwise use RTH open (6:30 AM PT) as early cutoff
            if allow_opening_trades_during_extended_hours and is_futures_ticker(trade_ticker):
                if not is_market_open(trade_ticker, ts_tz, allow_extended_hours=True):
                    continue
            elif current_time < trading_engine.market_open:
                continue

            # ===================================================================
            # PRICE EVENT: Publish PriceUpdatedEvent (event-driven architecture)
            # Subscribers handle all trade logic: exits, tighter stop, EMA
            # ===================================================================
            if event_type == "price":
                # OPTIMIZATION: Skip price events before first trade alert
                # No trades can exist yet, so nothing to monitor
                # (bypassed when trades carried over from previous day)
                if first_alert_ts and ts_tz < first_alert_ts and not has_open_carryover:
                    continue

                # OPTIMIZATION: Skip price events until we've processed at least one alert
                # (has_processed_alerts is pre-set to True when trades carry over)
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
                        backtest_run_id=backtest_run_id,
                    ),
                )
                timer.stop("price_event")

                # Capture equity snapshot from trade cache
                # Uses generation counter to skip recomputation when nothing changed
                from repositories.trades import _bt_cache, _bt_cache_generation, _bt_exits

                if _bt_cache is not None and backtest_run_id:
                    if _bt_cache_generation != _eq_last_gen:
                        # Cache changed — recompute day trades and realized P&L
                        _eq_last_gen = _bt_cache_generation
                        _eq_day_trades = [
                            t
                            for t in _bt_cache.values()
                            if str(t.get("backtest_run_id")) == backtest_run_id
                            and t.get("opened_at") is not None
                            and day_start_utc <= t["opened_at"] < day_end_utc
                        ]
                        _eq_realized = 0.0
                        _eq_open_trades = []
                        for t in _eq_day_trades:
                            if t["status"] == "closed":
                                _eq_realized += _get_trade_pnl_dollars(t)
                            else:
                                for ex in (_bt_exits or {}).get(str(t["id"]), []):
                                    _eq_realized += (
                                        float(ex.get("pnl_points") or 0)
                                        * contract_multiplier
                                        * ex.get("quantity", 1)
                                    )
                                if t["status"] == "open":
                                    _eq_open_trades.append(t)

                    equity = compute_equity_snapshot(
                        _eq_open_trades, _eq_realized, price, contract_multiplier
                    )
                    equity_curve.append([ts_tz.timestamp() * 1000, equity])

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

            # Skip alerts after market close (RTH mode only)
            # Extended hours case is already handled by the early event filter above
            if not (allow_opening_trades_during_extended_hours and is_futures_ticker(trade_ticker)):
                if current_time >= trading_engine.market_close:
                    continue

            # Update time context for this alert
            time_context.current_time = alert_time

            # Publish historical alert - subscribers handle qualification and trade opening
            # This is the same path as live trading, ensuring identical code paths
            # Pass alert_data to avoid N+1 DB fetch (backtester already loaded all alerts)
            timer.start("alert_event")
            alert_service = TradeAlertService(db_pool)
            skip_qual = bool(params.get("skip_qualification", False))
            published = await alert_service.publish_historical_alert(
                alert_id=alert_uuid,
                time_context=time_context,
                backtest_run_id=backtest_run_id or "",
                skip_qualification=skip_qual,
                alert_data=trade_alert,
            )
            timer.stop("alert_event")

            if not published:
                log_warning(f"Failed to publish alert {trade_alert_id}")

            # Mark that we've processed alerts - price events can now be monitored
            has_processed_alerts = True

            # Note: Qualification results and skipped alerts now collected from DB at end
            # This simplifies the backtester - it just publishes events and collects results

        # ===================================================================
        # GUARANTEED EOD EVENT
        # Inject a synthetic PriceUpdatedEvent at eod_exit_time so the
        # TradeMonitoringService EOD logic fires even if the last real
        # price tick arrived a few seconds early. Idempotent: if no
        # trades are open, check_exits is a no-op.
        # Always published so pending orders get cancelled at EOD.
        # Trade closing respects close_trades_at_end_of_rth inside
        # check_exits(). Skipped for same-day backtests when market
        # hasn't reached EOD yet.
        # ===================================================================
        mc = trading_engine.market_close
        eod_minute = mc.minute - 1
        eod_hour = mc.hour
        if eod_minute < 0:
            eod_minute = 59
            eod_hour -= 1
        eod_exit_time = dt_time(eod_hour, eod_minute)
        eod_dt = tz.localize(datetime.combine(backtest_date, eod_exit_time))
        market_past_eod = datetime.now(tz) >= eod_dt

        if not market_past_eod and has_processed_alerts:
            log_info(f"Skipping EOD close: market still open (EOD at {eod_exit_time})")

        if has_processed_alerts and price_timeline and not cancelled and market_past_eod:
            last_price = price_timeline[-1][1]
            time_context.current_time = eod_dt
            timer.start("eod_close")
            await get_event_bus().publish(
                "PriceUpdatedEvent",
                PriceUpdatedEvent(
                    ticker=trade_ticker,
                    price=last_price,
                    timestamp=eod_dt,
                    time_context=time_context,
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
                if still_open and close_trades_at_end_of_rth:
                    log_info(f"{len(still_open)} trades still open after EOD close, force-closing")
                    for trade in still_open:
                        await trading_engine.close_trade(
                            trade["id"], last_price, "eod_close", time_context=time_context
                        )

                # Cancel any remaining pending orders
                still_pending = await trading_engine.trade_repo.get_pending_trades_by_ticker(
                    trade_ticker
                )
                if still_pending:
                    log_info(
                        f"{len(still_pending)} pending orders still open after EOD, cancelling"
                    )
                    sim_closed_at = time_context.current_time if time_context else None
                    for pending in still_pending:
                        await trading_engine.trade_repo.cancel_trade(
                            pending["id"], status="expired", closed_at=sim_closed_at
                        )
                timer.stop("eod_safety_net")

            # Final equity snapshot after EOD close — reuse cached values
            if backtest_run_id:
                from repositories.trades import _bt_cache, _bt_cache_generation, _bt_exits

                if _bt_cache is not None:
                    # Refresh if cache changed since last snapshot
                    if _bt_cache_generation != _eq_last_gen:
                        _eq_last_gen = _bt_cache_generation
                        _eq_day_trades = [
                            t
                            for t in _bt_cache.values()
                            if str(t.get("backtest_run_id")) == backtest_run_id
                            and t.get("opened_at") is not None
                            and day_start_utc <= t["opened_at"] < day_end_utc
                        ]
                        _eq_realized = 0.0
                        _eq_open_trades = []
                        for t in _eq_day_trades:
                            if t["status"] == "closed":
                                _eq_realized += _get_trade_pnl_dollars(t)
                            else:
                                for ex in (_bt_exits or {}).get(str(t["id"]), []):
                                    _eq_realized += (
                                        float(ex.get("pnl_points") or 0)
                                        * contract_multiplier
                                        * ex.get("quantity", 1)
                                    )
                                if t["status"] == "open":
                                    _eq_open_trades.append(t)
                    equity = compute_equity_snapshot(
                        _eq_open_trades, _eq_realized, last_price, contract_multiplier
                    )
                    equity_curve.append([eod_dt.timestamp() * 1000, equity])

    finally:
        # =======================================================================
        # CLEANUP: Flush and disable batch mode for trade logs
        # =======================================================================
        pass  # Trade log batch cleanup handled in _run_backtest_impl

    # =======================================================================
    # HANDLE CANCELLATION
    # If cancelled, clean up and return early with partial results
    # =======================================================================
    if cancelled:
        if backtest_run_id:
            clear_cancelled(backtest_run_id)
        timer.stop("total")
        timer.log_summary(date_str, bt_short_id)
        return {
            "status": "cancelled",
            "date": date_str,
            "context_data": context_data,
        }

    # Clean up cancellation tracking
    if backtest_run_id:
        clear_cancelled(backtest_run_id)

    # =======================================================================
    # POST-PROCESSING: Check trades, annotate gaps, suppress empty days
    # =======================================================================
    closed_trades: list[TradeRowWithContext] = []
    if backtest_run_id and price_coverage:
        from repositories.trades import TradeRepository

        trade_repo = TradeRepository(db_pool)
        run_uuid = UUID(backtest_run_id) if isinstance(backtest_run_id, str) else backtest_run_id
        day_start_dt = tz.localize(datetime.combine(backtest_date, dt_time.min))
        day_end_dt = tz.localize(datetime.combine(backtest_date + timedelta(days=1), dt_time.min))
        from repositories.trades import CLOSED_STATUSES

        closed_trades = await trade_repo.get_trades_by_run(
            CLOSED_STATUSES, run_uuid, day_start_dt, day_end_dt, date_field="closed_at"
        )

        if not closed_trades and close_trades_at_end_of_rth:
            # No trades produced — suppress price coverage for this day (pure noise)
            # With extended hours, trades carry over between days, so intermediate
            # days may have 0 closed trades but still had meaningful trade activity.
            price_coverage = {}
        elif significant_gaps_raw:
            # Annotate significant gaps with trade activity
            gap_entries = price_coverage.get("significant_gaps")
            if isinstance(gap_entries, list):
                for gap_entry, raw_gap in zip(gap_entries, significant_gaps_raw, strict=True):
                    if not isinstance(gap_entry, dict):
                        continue
                    # raw_gap.start/.end are tz-aware datetimes (PT)
                    overlapping: list[str] = []
                    for t in closed_trades:
                        t_open = t["opened_at"]
                        t_close = t.get("closed_at") or day_end_dt
                        if t_open <= raw_gap.end and t_close >= raw_gap.start:
                            overlapping.append(f"{t['direction']} @ {float(t['entry_price']):.2f}")
                    if overlapping:
                        gap_entry["trades_open"] = cast(JsonValue, overlapping)

    # =======================================================================
    # LOG TIMING AND RETURN
    # =======================================================================
    timer.stop("total")
    timer.log_summary(date_str, bt_short_id)
    log_debug(f"  price_events_skipped: {price_events_skipped}")

    # Fetch all exits for closed trades (used for exit breakdown and circuit breaker)
    all_exits: dict[UUID, list[TradeExitRow]] = {}
    if closed_trades:
        trade_ids = [t["id"] for t in closed_trades]
        all_exits = await trade_repo.get_exits_for_trades(trade_ids)

    # Compute exit breakdown from exits
    exit_breakdown: dict[str, int] = {}
    for _tid, exits in all_exits.items():
        for ex in exits:
            reason = str(ex.get("exit_reason", "unknown"))
            exit_breakdown[reason] = exit_breakdown.get(reason, 0) + 1

    # Day P&L summary — uses calc_points_for_trade (same as compute_full_trade_stats)
    total_pnl = 0.0
    total_points = 0.0
    if closed_trades:
        total_pnl = sum(_get_trade_pnl_dollars(t) for t in closed_trades)
        total_points = sum(calc_points_for_trade(t) for t in closed_trades)
        wins = sum(1 for t in closed_trades if float(t.get("pnl_points", 0) or 0) > 0)
        losses = len(closed_trades) - wins
        emoji = "🟢💲" if total_pnl >= 0 else "🔴💲"
        summary = (
            f"{emoji} {date_str}: {len(closed_trades)} trades "
            f"({wins}W/{losses}L), P&L: ${total_pnl:+,.2f} / {total_points:+.1f}pts"
        )
    else:
        emoji = "⚪"
        summary = f"{emoji} {date_str}: 0 trades"
    log_info(summary)

    # Log exit breakdown if there were any exits
    if exit_breakdown:
        breakdown_parts = [f"{reason}: {count}" for reason, count in sorted(exit_breakdown.items())]
        log_info(f"Exits: {' | '.join(breakdown_parts)}")

    # Derive equity metrics from curve
    equity_metrics: dict[str, JsonValue] = {}
    if equity_curve:
        quantity = params.get("quantity", 1)
        dollar_per_point = contract_multiplier * quantity if contract_multiplier else None
        raw_metrics = compute_equity_metrics(equity_curve, dollar_per_point=dollar_per_point)
        equity_metrics = cast(dict[str, JsonValue], raw_metrics)
        equity_metrics["curve"] = cast(JsonValue, equity_curve)

    # Annotate circuit breaker events
    if closed_trades:
        cb_trades = []
        for t in closed_trades:
            exits = all_exits.get(t["id"], [])
            if any(e.get("exit_reason") == "daily_loss_circuit_breaker" for e in exits):
                cb_trades.append(t)

        if cb_trades:
            cb_closed_times = [t["closed_at"] for t in cb_trades if t["closed_at"] is not None]
            earliest_cb = min(cb_closed_times) if cb_closed_times else None
            cb_pnl = sum(_get_trade_pnl_dollars(t) for t in cb_trades)
            equity_metrics["circuit_breaker"] = cast(
                JsonValue,
                {
                    "triggered": True,
                    "triggered_at": earliest_cb.isoformat() if earliest_cb else None,
                    "trades_closed": len(cb_trades),
                    "daily_pnl_at_trigger": round(cb_pnl, 2),
                },
            )

    return {
        "status": "completed",
        "date": date_str,
        "exit_breakdown": cast(JsonValue, exit_breakdown) if exit_breakdown else None,
        "price_coverage": price_coverage if price_coverage else None,
        "context_data": context_data,
        "equity_metrics": equity_metrics if equity_metrics else None,
    }


# NOTE: _persist_confidences and _persist_trades functions removed
# Trades and confidences are now created via TradeManager during replay
# This ensures proper linkage with alerts (mark_alert_traded) and consistent data
