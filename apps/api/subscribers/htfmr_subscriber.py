"""HTFMR setup subscriber.

Listens to `TradeAlertStoredEvent` for LRCTAG / HTFPVTSWP alerts. On a
matching alert it applies the alert-time filters (side, slope-WT,
FVG-overlap) and:

- On pass → registers a `PendingHTFMRSetup` with the shared
  `HTFMRTriggerMonitor`. The monitor advances the setup on live price
  ticks until a trigger fires (or the window expires).
- On filter rejection → UPSERTs a `trade_alert_qualifications` record
  with `action='skip'`, `skip_reason='htfmr_<reason>'` so the Alerts
  page surfaces *why* the setup was dropped (overwriting the
  `'tts_only'` stamp the qualifier put there first).

The state machine + trigger publication lives in
`services/htfmr/monitor.py`. This file is the event-bus seam between
trade alerts and the state machine.

Runs in both live and backtest mode — backtests publish
`TradeAlertStoredEvent` for replayed alerts the same way live mode does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Optional
from uuid import UUID

from events import EventBus, TradeAlertStoredEvent
from repositories.alerts import AlertRepository
from services.htfmr import (
    HTFMR_SOURCES,
    HTFMRTriggerMonitor,
    build_setup_from_alert,
    htfmr_source_settings_for,
)
from services.htfmr.setup import check_fvg_overlap
from utils.logger import log_debug, log_error, log_info

if TYPE_CHECKING:
    import asyncpg

    from services.profile_config import ProfileConfigService


class HTFMRSetupSubscriber:
    """Builds pending HTFMR setups from LRCTAG / HTFPVTSWP alerts."""

    def __init__(
        self,
        *,
        get_db_pool: Callable[[], Optional["asyncpg.Pool"]],
        get_profile_config_service: Callable[[], Optional["ProfileConfigService"]],
        monitor: HTFMRTriggerMonitor,
    ) -> None:
        self._get_db_pool = get_db_pool
        self._get_profile_config_service = get_profile_config_service
        self._monitor = monitor

    async def handle(self, event: TradeAlertStoredEvent) -> None:
        """Maybe register a pending HTFMR setup from a stored origin alert."""
        if event.source not in HTFMR_SOURCES:
            return

        cfg_service = self._get_profile_config_service()
        if cfg_service is None:
            log_debug("[htfmr] subscriber: no profile config service; skipping")
            return

        try:
            htfmr_settings = await cfg_service.get_htfmr_settings()
        except Exception as e:  # noqa: BLE001
            log_error(f"[htfmr] subscriber: failed to load htfmr settings: {e}")
            return

        backtest_run_id = UUID(event.backtest_run_id) if event.backtest_run_id else None

        if not htfmr_settings.enabled:
            log_debug(f"[htfmr] master disabled — ignoring {event.source} for {event.ticker}")
            # Don't overwrite the qualifier's tts_only stamp — htfmr-disabled
            # is the steady state the qualifier already reflects accurately.
            return

        source_cfg = htfmr_source_settings_for(htfmr_settings, event.source)
        if source_cfg is None or not source_cfg.enabled:
            await self._stamp_skip(event, "htfmr_source_disabled", backtest_run_id)
            return

        self._monitor.set_dedup_window_min(htfmr_settings.source_dedup_window_min)

        side = _extract_side(event)
        slope_dir = _extract_slope_dir(event)

        pool = self._get_db_pool()
        if pool is None:
            log_debug("[htfmr] subscriber: no db pool; skipping")
            return

        # FVG-overlap is a DB-bound check. Do it before constructing the
        # setup so we don't allocate state for a filtered alert.
        try:
            if event.direction and await check_fvg_overlap(
                pool,
                ticker=event.ticker,
                direction=event.direction,
                alert_ts=event.timestamp,
                lookback_hr=htfmr_settings.fvg_overlap_lookback_hr,
            ):
                log_info(
                    f"[htfmr] dropped {event.source} {event.direction} {event.ticker}: "
                    f"recent same-direction FVGREV"
                )
                await self._stamp_skip(event, "htfmr_fvg_overlap", backtest_run_id)
                return
        except Exception as e:  # noqa: BLE001
            log_error(f"[htfmr] FVG-overlap check failed: {e}")
            return

        try:
            alert_uuid = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
        except (ValueError, TypeError):
            log_error(f"[htfmr] bad alert_id: {event.alert_id!r}")
            return

        setup, reason = build_setup_from_alert(
            alert_id=alert_uuid,
            origin_source=event.source,
            ticker=event.ticker,
            direction=event.direction,
            alert_price=event.price,
            alert_ts=event.timestamp,
            side=side,
            slope_dir=slope_dir,
            htfmr_settings=htfmr_settings,
            source_cfg=source_cfg,
        )
        if setup is None:
            log_debug(
                f"[htfmr] dropped {event.source} {event.ticker}: "
                f"reason={reason.value if reason else 'unknown'}"
            )
            await self._stamp_skip(
                event, f"htfmr_{reason.value}" if reason else "htfmr_unknown", backtest_run_id
            )
            return

        self._monitor.register_setup(setup)
        # Leave the qualifier's tts_only stamp alone for now — the alert is
        # in-flight (no trade yet). If the trigger fires later, the monitor's
        # UPSERT will overwrite with action='trade'.

    async def _stamp_skip(
        self,
        event: TradeAlertStoredEvent,
        skip_reason: str,
        backtest_run_id: Optional[UUID],
    ) -> None:
        """UPSERT a skip qualification on the origin alert so the Alerts
        page surfaces the HTFMR-specific rejection reason."""
        pool = self._get_db_pool()
        if pool is None:
            return
        try:
            alert_uuid = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
        except (ValueError, TypeError):
            return
        try:
            await AlertRepository(pool).upsert_qualification(
                alert_uuid,
                action="skip",
                skip_reason=skip_reason,
                tags=["htfmr"],
                backtest_run_id=backtest_run_id,
            )
        except Exception as e:  # noqa: BLE001
            log_error(f"[htfmr] skip-qualification UPSERT failed: {e}")


def _extract_side(event: TradeAlertStoredEvent) -> Optional[str]:
    """Parse the band/pivot side from the alert message.

    LRCTAG message: 'LRCTAG|MNQ1!|bearish|30448.26|upper|1.5|60|...'
    HTFPVTSWP message: 'HTFPVTSWP|<tvid>|MNQ1!|bullish|29812.0|1h'
        (HTFPVTSWP carries direction, not side — derive side from it)
    """
    msg = event.message or ""
    parts = msg.split("|")
    if event.source == "LRCTAG":
        if len(parts) >= 5:
            side = parts[4].strip().lower()
            if side in ("upper", "lower"):
                return side
        return None
    if event.source == "HTFPVTSWP":
        if event.direction == "bullish":
            return "lower"
        if event.direction == "bearish":
            return "upper"
    return None


def _extract_slope_dir(event: TradeAlertStoredEvent) -> Optional[str]:
    """Parse `slope_dir` from a LRCTAG alert payload (raw pipe position 8)."""
    if event.source != "LRCTAG":
        return None
    msg = event.message or ""
    parts = msg.split("|")
    if len(parts) <= 8:
        return None
    raw = parts[8].strip().lower()
    if raw in ("bull", "bear", "flat"):
        return raw
    return None


def register_htfmr_subscriber(
    *,
    event_bus: EventBus,
    get_db_pool: Callable[[], Optional["asyncpg.Pool"]],
    get_profile_config_service: Callable[[], Optional["ProfileConfigService"]],
) -> HTFMRTriggerMonitor:
    """Wire the HTFMR setup subscriber + trigger monitor onto the bus.

    Returns the monitor so the caller can also wire it to
    `PriceUpdatedEvent` (the monitor needs ticks to advance the state
    machine).

    Runs in both live and backtest modes — no `skip_during_backtest`
    flag. Backtests rely on this path to fire HTFMR triggers from
    replayed alerts + replayed price ticks.
    """
    from services.htfmr.pending_registry import set_active_monitor

    monitor = HTFMRTriggerMonitor(get_db_pool=get_db_pool)
    sub = HTFMRSetupSubscriber(
        get_db_pool=get_db_pool,
        get_profile_config_service=get_profile_config_service,
        monitor=monitor,
    )
    event_bus.subscribe("TradeAlertStoredEvent", sub.handle)
    event_bus.subscribe("PriceUpdatedEvent", monitor.on_price_event)
    # Register the singleton so the BT loop's price-event optimization can
    # consult `has_pending_setups()` to know whether HTFMR needs ticks.
    set_active_monitor(monitor)
    log_info("HTFMR subscriber + trigger monitor registered")
    return monitor
