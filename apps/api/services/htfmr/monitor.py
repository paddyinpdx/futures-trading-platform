"""HTFMR trigger monitor + 1m bar aggregator.

HTFMR is the runtime mechanism (umbrella term) that turns existing LRCTAG
and HTFPVTSWP trade alerts into trades. It is NOT an alert source — there
is no "HTFMR" row in `trade_alerts`. The trade row that opens preserves
`source = LRCTAG | HTFPVTSWP` (the alert that started the chain), with
`metadata.htfmr` carrying the synthetic-zone geometry resolved at trigger
time.

State machine:

    setup registered (armed) ← LRCTAG / HTFPVTSWP fires + filters pass
            ↓
    tagged                    ← 1m bar wicks the far edge of the synthetic zone
            ↓
    triggered                 ← subsequent 1m bar closes back through the near edge
            ↓
    source-dedup gate         ← no same-category trade (LRCTAG or HTFPVTSWP) opened in last N min
            ↓
    UPSERT qualification on the origin alert (action='trade', tags=['htfmr', ...])
            ↓
    publish TradeAlertQualifiedEvent (alert_id = origin alert, source = origin source,
                                       trade_alert_qualification_id = the new qual row,
                                       metadata.htfmr = resolved geometry)

The aggregator and state machine mirror `simulate_alert` in
`scripts/analysis/replay_lrctag_synthetic_zone.py`. Any divergence will
break backtest parity.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable, Optional
from uuid import UUID

import asyncpg
import pytz

from constants.market import PT_TZ
from events import TradeAlertQualifiedEvent, get_event_bus
from repositories.alerts import AlertRepository
from repositories.trades import TradeRepository
from utils.logger import log_debug, log_error, log_info, log_warning

from .config import HTFMR_SOURCES
from .setup import PendingHTFMRSetup

if TYPE_CHECKING:
    from context.time import TimeContext
    from events import PriceUpdatedEvent


@dataclass
class _LiveBar:
    """In-progress 1m OHLC bar (PT minute-aligned)."""

    minute_start: datetime  # PT minute-of-day start
    open: float
    high: float
    low: float
    close: float


class OneMinuteBarAggregator:
    """Per-ticker tick → 1m OHLC bar aggregator (PT minute-aligned).

    Mirrors `aggregate_to_1m` in the backtest scripts. The aggregator
    surfaces closed bars (1m bars whose minute has ended) one at a time
    via `on_tick`; the caller iterates each closed bar through whatever
    state machines depend on it.
    """

    def __init__(self) -> None:
        self._current: dict[str, _LiveBar] = {}

    def on_tick(self, ticker: str, price: float, ts: datetime) -> Optional[_LiveBar]:
        """Update the in-progress bar with one tick.

        Returns the just-closed prior bar if this tick crosses a minute
        boundary, else None. The returned bar is a *copy* — safe for the
        caller to mutate.
        """
        ts_pt = ts.astimezone(PT_TZ)
        minute_start = ts_pt.replace(second=0, microsecond=0)

        current = self._current.get(ticker)
        if current is None:
            self._current[ticker] = _LiveBar(
                minute_start=minute_start,
                open=price,
                high=price,
                low=price,
                close=price,
            )
            return None

        if minute_start == current.minute_start:
            current.high = max(current.high, price)
            current.low = min(current.low, price)
            current.close = price
            return None

        # New minute: emit prior bar, start a fresh one with this tick.
        closed = _LiveBar(
            minute_start=current.minute_start,
            open=current.open,
            high=current.high,
            low=current.low,
            close=current.close,
        )
        self._current[ticker] = _LiveBar(
            minute_start=minute_start,
            open=price,
            high=price,
            low=price,
            close=price,
        )
        return closed

    def peek_current(self, ticker: str) -> Optional[_LiveBar]:
        """Return the in-progress bar (without closing it). Used by tests."""
        return self._current.get(ticker)


class HTFMRTriggerMonitor:
    """Owns the HTFMR setup registry and the 1m state machine.

    Lifecycle:
        register_setup(setup)  — called by HTFMRSetupSubscriber on a fresh alert
        on_price_event(event)  — wired to PriceUpdatedEvent on the bus

    The monitor is single-process state. In multi-process backtests each
    worker keeps its own setup map; the source-dedup gate at trigger time
    queries `keryx_trades` (scoped by backtest_run_id when applicable) so
    duplicate triggers across processes are still suppressed.
    """

    def __init__(
        self,
        get_db_pool: Callable[[], Optional[asyncpg.Pool]],
    ) -> None:
        self._get_db_pool = get_db_pool
        self._setups_by_ticker: dict[str, list[PendingHTFMRSetup]] = {}
        self._aggregator = OneMinuteBarAggregator()
        self._dedup_window_min: float = 180.0

    # --- setup registry --------------------------------------------------

    def register_setup(self, setup: PendingHTFMRSetup) -> None:
        """Add a new pending setup to the registry."""
        bucket = self._setups_by_ticker.setdefault(setup.ticker, [])
        bucket.append(setup)
        log_info(
            f"[htfmr] registered setup: source={setup.origin_source} "
            f"side={setup.side} dir={setup.direction} alert_price={setup.alert_price:.2f} "
            f"near={setup.zone.near_edge:.2f} far={setup.zone.far_edge:.2f} "
            f"expires_at={setup.expires_at.astimezone(PT_TZ):%Y-%m-%d %H:%M %Z}"
        )

    def set_dedup_window_min(self, minutes: float) -> None:
        """Update the source-dedup window from the active profile."""
        self._dedup_window_min = float(minutes)

    def active_setups(self, ticker: Optional[str] = None) -> list[PendingHTFMRSetup]:
        """Return live setups (helper for tests + dashboard)."""
        if ticker is not None:
            return list(self._setups_by_ticker.get(ticker, []))
        out: list[PendingHTFMRSetup] = []
        for bucket in self._setups_by_ticker.values():
            out.extend(bucket)
        return out

    # --- price-event entry point -----------------------------------------

    async def on_price_event(self, event: "PriceUpdatedEvent") -> None:
        """Advance every active setup's state machine on a price tick.

        Runs in both live mode and backtest mode. Backtest replays publish
        `PriceUpdatedEvent` with `time_context` populated; the monitor
        uses the event timestamp regardless of mode, so the same state
        machine drives both.
        """
        ticker = event.ticker
        bucket = self._setups_by_ticker.get(ticker)
        if not bucket:
            return

        closed_bar = self._aggregator.on_tick(ticker, event.price, event.timestamp)
        if closed_bar is None:
            return

        triggered: list[PendingHTFMRSetup] = []
        remaining: list[PendingHTFMRSetup] = []
        bar_ts_utc = closed_bar.minute_start.astimezone(timezone.utc)

        for setup in bucket:
            if bar_ts_utc >= setup.expires_at:
                log_debug(
                    f"[htfmr] setup {setup.alert_id} expired before trigger "
                    f"(bar={closed_bar.minute_start:%Y-%m-%d %H:%M %Z})"
                )
                continue
            if bar_ts_utc < setup.alert_ts:
                remaining.append(setup)
                continue

            advanced = self._advance(setup, closed_bar)
            if advanced is _TRIGGERED:
                triggered.append(setup)
            elif advanced is _KEEP:
                remaining.append(setup)

        self._setups_by_ticker[ticker] = remaining

        backtest_run_id = event.backtest_run_id
        # Capture the bar-closing event's time_context for backtests so
        # downstream TradeService.create_market_order_for_trade_alert can
        # resolve the historical price for entry. Live mode passes None.
        time_context = event.time_context
        for setup in triggered:
            try:
                await self._fire_trigger(setup, closed_bar, backtest_run_id, time_context)
            except Exception as e:  # noqa: BLE001
                log_error(f"[htfmr] _fire_trigger failed for {setup.alert_id}: {e}")

    # --- state machine ---------------------------------------------------

    def _advance(self, setup: PendingHTFMRSetup, bar: _LiveBar) -> "_StateOutcome":
        is_short = setup.is_short
        far = setup.zone.far_edge
        near = setup.zone.near_edge

        if not setup.tagged:
            tag_hit = (is_short and bar.high >= far) or ((not is_short) and bar.low <= far)
            if tag_hit:
                setup.tagged = True
            return _KEEP

        trigger = (is_short and bar.close < near) or ((not is_short) and bar.close > near)
        if trigger:
            setup.triggered_at = bar.minute_start
            return _TRIGGERED
        return _KEEP

    # --- trigger fire ----------------------------------------------------

    async def _fire_trigger(
        self,
        setup: PendingHTFMRSetup,
        bar: _LiveBar,
        backtest_run_id: Optional[str],
        time_context: Optional["TimeContext"] = None,
    ) -> None:
        """Run source-dedup gate, then publish TradeAlertQualifiedEvent on
        the *original* alert (no synthesized alert row).

        `time_context` is captured from the bar-closing PriceUpdatedEvent
        in backtest mode so TradeService can resolve historical prices for
        the entry. None in live mode.
        """
        pool = self._get_db_pool()
        if pool is None:
            log_warning("[htfmr] trigger fire skipped: no db pool")
            return

        entry_price = bar.close
        bar_ts_utc = bar.minute_start.astimezone(timezone.utc)

        backtest_run_uuid = UUID(backtest_run_id) if backtest_run_id else None

        if await self._dedup_blocks_trigger(pool, setup, bar_ts_utc, backtest_run_uuid):
            log_info(
                f"[htfmr] trigger blocked by source-dedup: {setup.origin_source} "
                f"{setup.direction} {setup.ticker} entry={entry_price:.2f}"
            )
            return

        # Resolve absolute SL from far edge ± sl_pad → convert to entry-relative
        # points so the existing StopLossSettings.initial path can handle it.
        if setup.is_short:
            sl_price = setup.zone.far_edge + setup.sl_pad_pts
        else:
            sl_price = setup.zone.far_edge - setup.sl_pad_pts
        sl_initial_pts = abs(sl_price - entry_price)

        htfmr_meta: dict[str, object] = {
            "origin_source": setup.origin_source,
            "origin_alert_id": str(setup.alert_id),
            "alert_price": setup.alert_price,
            "alert_ts": setup.alert_ts.isoformat(),
            "side": setup.side,
            "slope_dir": setup.slope_dir,
            "near_edge": setup.zone.near_edge,
            "far_edge": setup.zone.far_edge,
            "zone_width": setup.zone.width,
            "near_offset": setup.zone.near_offset,
            "sl_price": sl_price,
            "sl_initial_pts": sl_initial_pts,
            "sl_pad_pts": setup.sl_pad_pts,
            "tp1_pts": setup.tp1_pts,
            "tp2_pts": setup.tp2_pts,
            "trigger_bar_ts": bar.minute_start.isoformat(),
        }
        metadata: dict[str, object] = {"htfmr": htfmr_meta}

        # UPSERT a "trade" qualification on the *original* alert so the
        # Alerts page shows the Trade badge on the LRCTAG/HTFPVTSWP row
        # via the same has_trade path FVGREV uses.
        qualification_id = await self._upsert_trade_qualification(
            pool=pool,
            alert_id=setup.alert_id,
            origin_source=setup.origin_source,
            backtest_run_id=backtest_run_uuid,
        )
        if qualification_id is None:
            log_warning(
                f"[htfmr] failed to UPSERT qualification for {setup.alert_id}; skipping trigger"
            )
            return

        qualified_event = TradeAlertQualifiedEvent(
            alert_id=str(setup.alert_id),
            ticker=setup.ticker,
            source=setup.origin_source,
            message=_synth_qualified_message(setup, entry_price),
            direction=setup.direction,
            price=entry_price,
            icons="↺",
            timestamp=datetime.now(pytz.UTC),
            trade_alert_qualification_id=str(qualification_id),
            qualification_details={
                "action": "trade",
                "tags": ["htfmr", f"origin_{setup.origin_source.lower()}"],
            },
            qualification_tags=["htfmr", f"origin_{setup.origin_source.lower()}"],
            metadata=metadata,  # type: ignore[arg-type]
            time_context=time_context,
            backtest_run_id=backtest_run_id,
        )
        await get_event_bus().publish("TradeAlertQualifiedEvent", qualified_event)

        log_info(
            f"[htfmr] TRIGGER fired: {setup.origin_source} → trade "
            f"{setup.direction} {setup.ticker} entry={entry_price:.2f} "
            f"tp1={setup.tp1_pts:g} tp2={setup.tp2_pts:g} sl_initial={sl_initial_pts:.2f}pt"
        )

    async def _dedup_blocks_trigger(
        self,
        pool: asyncpg.Pool,
        setup: PendingHTFMRSetup,
        bar_ts_utc: datetime,
        backtest_run_id: Optional[UUID],
    ) -> bool:
        """Block if a same-direction trade from EITHER HTFMR origin source
        opened in the last `dedup_window_min` minutes.

        `keryx_trades` has no `source` column — the alert source is
        derived via JOIN through `trade_alert_qualifications →
        trade_alerts`. `direction` on trades is `long`/`short`, while
        setups carry `bullish`/`bearish`; we map at the boundary.

        Scoped to `backtest_run_id` when set so live/BT and BT/BT pools
        don't dedup against each other.
        """
        window_min = self._dedup_window_min
        if window_min <= 0:
            return False
        cutoff = bar_ts_utc - timedelta(minutes=window_min)
        trade_direction = "long" if setup.direction == "bullish" else "short"
        return await TradeRepository(pool).has_recent_trade_from_sources(
            ticker=setup.ticker,
            direction=trade_direction,
            sources=list(HTFMR_SOURCES),
            opened_after=cutoff,
            backtest_run_id=backtest_run_id,
        )

    async def _upsert_trade_qualification(
        self,
        *,
        pool: asyncpg.Pool,
        alert_id: UUID,
        origin_source: str,
        backtest_run_id: Optional[UUID],
    ) -> Optional[UUID]:
        """UPSERT a trade-action qualification on the origin alert.

        Reuses `AlertRepository.store_qualification`, whose
        `(trade_alert_id, COALESCE(backtest_run_id, ...))` UPSERT key handles
        the "qualifier already stamped tts_only" case — we overwrite that row
        with action='trade'. action='trade' bypasses qual-batching so the FK
        the new trade references is written immediately.
        """
        try:
            return await AlertRepository(pool).upsert_qualification(
                alert_id,
                action="trade",
                tags=["htfmr", f"origin_{origin_source.lower()}"],
                backtest_run_id=backtest_run_id,
            )
        except Exception as e:  # noqa: BLE001
            log_error(f"[htfmr] qualification UPSERT failed: {e}")
            return None


def _synth_qualified_message(setup: PendingHTFMRSetup, entry_price: float) -> str:
    """Compose a message string for the synthesized qualified event.

    Not stored anywhere — this is only consumed by downstream subscribers
    (TTS, websocket broadcast) for the "trade opening from this alert"
    notification. The actual alert row's `tv_alert_message` is unchanged.
    """
    return (
        f"{setup.origin_source}→trade|{setup.ticker}|{setup.direction}|"
        f"{entry_price:.2f}|side={setup.side}"
    )


class _StateOutcome:
    def __init__(self, label: str) -> None:
        self._label = label

    def __repr__(self) -> str:  # pragma: no cover
        return f"_StateOutcome({self._label})"


_KEEP = _StateOutcome("keep")
_TRIGGERED = _StateOutcome("triggered")


# The active-monitor singleton + has_pending_setups() live in
# `pending_registry` (a dependency-free module) so the backtester can consult
# pending state without importing this module's repository dependencies.

__all__ = [
    "HTFMRTriggerMonitor",
    "OneMinuteBarAggregator",
]
