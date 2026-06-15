"""
Alert Subscribers - Event-driven alert processing

Handles the flow: TradeAlertStoredEvent → qualification → TradeAlertQualifiedEvent → trade opening

AlertQualifierSubscriber:
    - Subscribes to TradeAlertStoredEvent
    - Fetches levels, zones, market conditions
    - Builds TradeGatingContext with external state
    - Runs qualification pipeline (gates)
    - Publishes TradeAlertQualifiedEvent or TradeAlertDisqualifiedEvent

TradeOpeningSubscriber:
    - Subscribes to TradeAlertQualifiedEvent
    - Thin dispatcher: reads action from qualification_details
    - action="trade" → opens trade via trading engine
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Callable, Optional, cast
from uuid import UUID

import asyncpg
import pytz

from constants.market import CB_ENTRY_BUFFER_FACTOR, TIMEZONE_PT
from utils.instruments import is_market_open
from domain.types import (
    FVGZoneDict,
    JsonValue,
    LevelLookupDict,
    NearestLevelDict,
    ParsedTradeAlertDict,
    QualificationConfigDict,
    QualificationData,
    QualificationHandlerResultDict,
    SystemConfigDict,
    TradeOpeningHandlerResultDict,
)

if TYPE_CHECKING:
    from context.time import TimeContext
    from services.profile_config import ProfileConfigService
    from services.trading import TradeService
    from services.trading._qualification import (
        TradeAlertQualificationResult,
        TradeAlertQualifier,
        TradeGatingContext,
    )
from events import (
    EventBus,
    TradeAlertStoredEvent,
    TradeAlertQualifiedEvent,
    TradeAlertDisqualifiedEvent,
    get_event_bus,
)
from repositories.levels import LevelRepository
from repositories.prices import PriceRepository
from repositories.zones import ZoneRepository
from services.price_provider import PriceProvider
from schemas.trading_profiles import (
    ExitSettings,
    PositionSettings,
    ProfileSettings,
)
from services.data_availability import (
    ALERT_TYPE_TO_SOURCES,
    TTS_ONLY_SOURCES,
    _build_usable_alert_pairs,
)
from services.trading._dir_change_filter import HTF_MEAN_REVERSION_SOURCES
from services.profile_config import ProfileValidationError
from utils.logger import log_debug, log_info, log_error, log_warning
from utils.transformers import safe_jsonb

# Reverse mapping: source code → alert type config key (e.g., "FVGREV" → "fvgrev")
_SOURCE_TO_ALERT_TYPE: dict[str, str] = {
    source: alert_type
    for alert_type, sources in ALERT_TYPE_TO_SOURCES.items()
    for source in sources
}


def _get_alert_type_key(source: str) -> str | None:
    """Map a source code to its alert type config key, handling BBREV variants."""
    from constants.market import is_bbrev_source

    result = _SOURCE_TO_ALERT_TYPE.get(source)
    if result is None and is_bbrev_source(source):
        return "bbrev"
    return result


def _is_confirmed_reversal(event: TradeAlertStoredEvent) -> bool:
    """True for a confirmed HTF mean-reversion alert (LRCTAG/HTFPVTSWP `rev`).

    The `metadata.htf_mean_reversion` payload (built by the parser) is the
    discriminator between a confirmed reversal (trade-opening) and the raw
    tag/sweep (TTS-only). The two share a source string.

    `safe_jsonb` coerces the JSON-string form that backtest replay surfaces
    (asyncpg doesn't auto-decode JSONB) — without it, confirmed reversals are
    misread as raw tags and HTF sources never open trades in backtests."""
    md = safe_jsonb(event.metadata)
    return bool(md and md.get("htf_mean_reversion"))


def _extract_bbrev_bbr(message: str) -> float | None:
    """Extract the BB %B value from a BBREV alert message.

    Format: BBREV_CROSS|ticker|dir|desc|price|overext|pen|lookback|bbr
    Returns the bbr float (field index 8) or None if unparseable.
    """
    parts = message.split("|")
    if len(parts) < 9:
        return None
    try:
        return float(parts[8])
    except (ValueError, IndexError):
        return None


# =============================================================================
# Qualification batch mode — wrappers around repositories.alerts batch functions.
# The backtester uses these to avoid importing repositories directly.
# =============================================================================


def enable_qual_batch_mode() -> None:
    """Enable qualification batch accumulation for backtest."""
    from utils.qual_batch import enable_qual_batch_mode as _enable

    _enable()


def disable_qual_batch_mode() -> None:
    """Disable qualification batch accumulation."""
    from utils.qual_batch import disable_qual_batch_mode as _disable

    _disable()


def get_qual_batch_size() -> int:
    """Return number of pending batched qualification records."""
    from utils.qual_batch import get_qual_batch_size as _get_size

    return _get_size()


async def flush_qual_batch(db_pool: asyncpg.Pool) -> int:
    """Flush batched qualification records to DB. Returns count flushed."""
    from repositories.alerts import flush_qual_batch as _flush

    return await _flush(db_pool)


class AlertQualifierSubscriber:
    """
    Qualifies trade alerts and publishes qualification results.

    Subscribes to: TradeAlertStoredEvent
    Publishes: TradeAlertQualifiedEvent or TradeAlertDisqualifiedEvent
    """

    def __init__(
        self,
        get_db_pool: Callable[[], asyncpg.Pool | None],
        get_profile_config_service: Callable[[], ProfileConfigService | None],
        get_price_provider: Optional[Callable[[], PriceProvider | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_profile_config_service = get_profile_config_service
        self.get_price_provider = get_price_provider

    def _create_qualifier(
        self, settings: ProfileSettings, system_config: SystemConfigDict
    ) -> TradeAlertQualifier:
        from services.trading._qualification import TradeAlertQualifier

        tz = pytz.timezone(system_config.get("timezone", TIMEZONE_PT))
        # exclude alert_types (used for routing, not qualification gating)
        qualifier_config: QualificationConfigDict = cast(
            QualificationConfigDict,
            settings.qualification.model_dump(exclude={"alert_types"}),
        )

        return TradeAlertQualifier(qualifier_config, tz)

    async def handle(self, event: TradeAlertStoredEvent) -> QualificationHandlerResultDict:
        """
        Qualify a stored trade alert.

        1. Fetch levels, zones, market conditions from DB
        2. Run qualification pipeline
        3. Store confidence record
        4. Publish TradeAlertQualifiedEvent or TradeAlertDisqualifiedEvent

        Returns:
            Dict with qualification result for callers that need synchronous processing
            (e.g., backtester). Event bus ignores return value.
        """
        from repositories.alerts import AlertRepository
        from utils.qual_batch import record_qual_outcome

        _bt_meta_date: str | None = None
        if event.backtest_run_id:
            from utils.time import now_pt, trading_date_for

            if event.time_context and event.time_context.current_time:
                _bt_meta_date = trading_date_for(event.time_context.current_time).isoformat()
            else:
                _bt_meta_date = trading_date_for(now_pt()).isoformat()

        def _record_outcome(action: str, skip_reason: str | None = None) -> None:
            if _bt_meta_date is not None:
                record_qual_outcome(event.source, action, skip_reason, _bt_meta_date)

        db_pool = self.get_db_pool()
        if not db_pool:
            log_error("AlertQualifierSubscriber: No database pool available")
            return {
                "action": "error",
                "reason": "no_db_pool",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        effective_backtest_run_id: Optional[UUID] = None
        if event.backtest_run_id:
            effective_backtest_run_id = (
                UUID(event.backtest_run_id)
                if isinstance(event.backtest_run_id, str)
                else event.backtest_run_id
            )

        # TTS-only sources (incl. raw LRCTAG/HTFPVTSWP tags) are stored for TTS
        # only — record skip and stop before any gate runs. A CONFIRMED HTF
        # mean-reversion alert shares the LRCTAG/HTFPVTSWP source but carries
        # `metadata.htf_mean_reversion`; it bypasses this short-circuit and flows
        # through the normal qualifier (so it inherits last-entry/window/CB gates
        # like FVGREV — the FVGREV-only gates no-op by source).
        if event.source in TTS_ONLY_SOURCES and not _is_confirmed_reversal(event):
            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            await AlertRepository(db_pool).store_early_disqualification(
                alert_id, "tts_only", effective_backtest_run_id
            )
            _record_outcome("skip", "tts_only")
            log_debug(f"TTS-only alert stored: {event.source} {event.direction} at {event.price}")
            return {
                "action": "skip",
                "reason": "tts_only",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        settings: Optional[ProfileSettings] = None
        profile_config_service = self.get_profile_config_service()
        if not profile_config_service:
            log_warning("AlertQualifierSubscriber: No profile config service available")
            return {
                "action": "error",
                "reason": "no_profile_config_service",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        # Single path: ProfileConfigService handles both live (DB lookup)
        # and backtest (override set by backtest_service) transparently.
        try:
            settings = await profile_config_service.get_profile_settings()
        except ProfileValidationError as e:
            log_warning(f"Failed to load profile settings: {e}")
            return {
                "action": "error",
                "reason": str(e),
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        if not settings:
            log_warning("AlertQualifierSubscriber: No profile settings, cannot qualify")
            return {
                "action": "error",
                "reason": "no_profile_settings",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        alert_repo = AlertRepository(db_pool)

        # =======================================================================
        # (SOURCE, TICKER) VALIDATION
        # Check if this alert's (source, ticker) matches the profile's configured
        # alert types. This is the SINGLE SOURCE OF TRUTH for alert eligibility -
        # both live and backtest paths go through here.
        # =======================================================================
        position_ticker = settings.position.ticker
        usable_pairs = _build_usable_alert_pairs(settings, position_ticker)

        alert_pair = (event.source, event.ticker)
        log_debug(
            f"Source/ticker validation: alert={alert_pair}, usable={usable_pairs}, "
            f"alert_types={settings.qualification.alert_types}"
        )

        if alert_pair not in usable_pairs:
            # Distinguish "alert type disabled" from "actual ticker mismatch".
            # BBREV_CROSS is now in TTS_ONLY_SOURCES so it never reaches this
            # block (qualifier short-circuits earlier) — no special branch.
            known_sources = {s for codes in ALERT_TYPE_TO_SOURCES.values() for s in codes}
            if event.source not in known_sources:
                reason = f"unknown_alert_source: {event.source}"
            elif event.ticker != position_ticker:
                reason = f"alert_ticker_mismatch: {event.ticker} (expected {position_ticker})"
            else:
                reason = f"alert_type_disabled: {event.source}"

            log_debug(
                f"Skipping alert {event.alert_id}: {alert_pair} "
                f"not in profile's configured pairs: {usable_pairs}"
            )
            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            backtest_run_uuid = (
                UUID(effective_backtest_run_id)
                if isinstance(effective_backtest_run_id, str)
                else effective_backtest_run_id
            )
            qual_id = await alert_repo.store_early_disqualification(
                alert_id, reason, backtest_run_uuid
            )
            await self._publish_disqualified(
                event,
                reason=reason,
                result=None,
            )
            _record_outcome("skip", reason)
            return {
                "action": "disqualified",
                "reason": reason,
                "qualification_tags": [],
                "trade_alert_qualification_id": str(qual_id),
            }

        # =======================================================================
        # ALLOWED TRADING WINDOW CHECK
        # Alert types can restrict trading to specific time windows. This must
        # run before qualification gates so the skip reason is correct (e.g.,
        # "outside_allowed_window" instead of a misleading gate rejection).
        # =======================================================================
        alert_type_key = _get_alert_type_key(event.source)
        if alert_type_key:
            alert_type_cfg = getattr(settings.qualification.alert_types, alert_type_key, None)
            if alert_type_cfg and alert_type_cfg.allowed_windows:
                enabled_windows = [w for w in alert_type_cfg.allowed_windows if w.enabled]
                if enabled_windows:
                    tz = pytz.timezone(
                        profile_config_service.system_config.get("timezone", TIMEZONE_PT)
                    )
                    if event.time_context and event.time_context.current_time:
                        current_time = event.time_context.current_time.astimezone(tz)
                    else:
                        current_time = datetime.now(tz)
                    current_minutes = current_time.hour * 60 + current_time.minute

                    def _in_window(start: int, end: int) -> bool:
                        if start <= end:
                            return start <= current_minutes <= end
                        # Overnight window wraps past midnight (e.g., 15:00→06:30)
                        return current_minutes >= start or current_minutes <= end

                    in_window = False
                    for w in enabled_windows:
                        s_parts = w.start.split(":")
                        e_parts = w.end.split(":")
                        start_m = int(s_parts[0]) * 60 + int(s_parts[1])
                        end_m = int(e_parts[0]) * 60 + int(e_parts[1])
                        if _in_window(start_m, end_m):
                            in_window = True
                            break

                    if not in_window:
                        hh, mm = divmod(current_minutes, 60)
                        reason = f"outside_allowed_window:{hh:02d}:{mm:02d}"
                        log_debug(
                            f"Skipping alert {event.alert_id}: {event.source} "
                            f"outside allowed windows at {hh:02d}:{mm:02d}"
                        )
                        alert_id = (
                            UUID(event.alert_id)
                            if isinstance(event.alert_id, str)
                            else event.alert_id
                        )
                        backtest_run_uuid = (
                            UUID(effective_backtest_run_id)
                            if isinstance(effective_backtest_run_id, str)
                            else effective_backtest_run_id
                        )
                        qual_id = await alert_repo.store_early_disqualification(
                            alert_id, reason, backtest_run_uuid
                        )
                        await self._publish_disqualified(
                            event,
                            reason=reason,
                            result=None,
                        )
                        _record_outcome("skip", reason)
                        return {
                            "action": "disqualified",
                            "reason": reason,
                            "qualification_tags": [],
                            "trade_alert_qualification_id": str(qual_id),
                        }

        # =======================================================================
        # HTF MEAN-REVERSION ENTRY GATES (confirmed reversals only)
        # FVG-overlap + source-dedup need DB access (the indicator can't see
        # Keryx's alert/trade history). Only confirmed LRCTAG/HTFPVTSWP reach
        # here — raw tags short-circuited above as tts_only.
        # =======================================================================
        if _is_confirmed_reversal(event) and event.source in HTF_MEAN_REVERSION_SOURCES:
            from services.alerts._htf_reversion_gates import (
                direction_blocks,
                fvg_overlap_blocks,
                source_dedup_blocks,
            )

            _src_key = _get_alert_type_key(event.source)
            _src_cfg = (
                getattr(settings.qualification.alert_types, _src_key, None) if _src_key else None
            )
            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            backtest_run_uuid = (
                UUID(effective_backtest_run_id)
                if isinstance(effective_backtest_run_id, str)
                else effective_backtest_run_id
            )
            _htf_skip: Optional[str] = None
            if _src_cfg is not None and event.direction:
                if direction_blocks(_src_cfg.enabled_directions, event.direction):
                    _htf_skip = "direction_filtered"
                elif await fvg_overlap_blocks(
                    db_pool,
                    ticker=event.ticker,
                    direction=event.direction,
                    alert_ts=event.timestamp,
                    lookback_hr=_src_cfg.fvg_overlap_lookback_hr,
                ):
                    _htf_skip = "fvg_overlap"
                elif await source_dedup_blocks(
                    db_pool,
                    ticker=event.ticker,
                    direction=event.direction,
                    alert_ts=event.timestamp,
                    window_min=_src_cfg.source_dedup_window_min,
                    backtest_run_id=backtest_run_uuid,
                ):
                    _htf_skip = "source_dedup"
            if _htf_skip is not None:
                qual_id = await alert_repo.store_early_disqualification(
                    alert_id, _htf_skip, backtest_run_uuid
                )
                await self._publish_disqualified(event, reason=_htf_skip, result=None)
                _record_outcome("skip", _htf_skip)
                log_info(f"HTF reversion gate blocked: {_htf_skip} | {event.message}", "🚫")
                return {
                    "action": "disqualified",
                    "reason": _htf_skip,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": str(qual_id),
                }

        # =======================================================================
        # EMATAG COOLDOWN GATE (native trend-continuation source)
        # The detector fires on every pullback tag; keep EMATAG to one position
        # per trend leg by skipping a same-direction entry within the source's
        # cooldown window of the last EMATAG entry.
        # =======================================================================
        if event.source == "EMATAG" and event.direction:
            from services.alerts._htf_reversion_gates import (
                ematag_cooldown_blocks,
                ematag_regime_flat_blocks,
            )

            backtest_run_uuid = (
                UUID(effective_backtest_run_id)
                if isinstance(effective_backtest_run_id, str)
                else effective_backtest_run_id
            )
            _ematag_cfg = settings.qualification.alert_types.ematag
            _ematag_skip: Optional[str] = None
            if await ematag_regime_flat_blocks(
                db_pool,
                ticker=event.ticker,
                alert_ts=event.timestamp,
                cfg=_ematag_cfg.regime_gate,
            ):
                _ematag_skip = "ematag_regime_flat"
            elif await ematag_cooldown_blocks(
                db_pool,
                ticker=event.ticker,
                direction=event.direction,
                alert_ts=event.timestamp,
                cooldown_min=_ematag_cfg.cooldown_min,
                backtest_run_id=backtest_run_uuid,
            ):
                _ematag_skip = "ematag_cooldown"
            if _ematag_skip is not None:
                alert_id = (
                    UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
                )
                qual_id = await alert_repo.store_early_disqualification(
                    alert_id, _ematag_skip, backtest_run_uuid
                )
                await self._publish_disqualified(event, reason=_ematag_skip, result=None)
                _record_outcome("skip", _ematag_skip)
                return {
                    "action": "disqualified",
                    "reason": _ematag_skip,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": str(qual_id),
                }

        # =======================================================================
        # BBREV MIDLINE FILTER
        # Dead code path: BBREV_CROSS is now in TTS_ONLY_SOURCES, so the
        # qualifier short-circuits before reaching here. Kept as defensive
        # in case BBREV is ever re-enabled as a trade-opening pathway —
        # then this midline filter would resume guarding entries.
        # =======================================================================
        from constants.market import is_bbrev_source

        if is_bbrev_source(event.source):
            bbr = _extract_bbrev_bbr(event.message)
            if bbr is not None:
                skip = (event.direction == "bearish" and bbr < 0.5) or (
                    event.direction == "bullish" and bbr > 0.5
                )
                if skip:
                    reason = f"bbr_past_midline:{bbr:.4f}"
                    log_debug(f"Skipping BBREV {event.direction}: BB %B={bbr:.4f} past midline")
                    alert_id = (
                        UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
                    )
                    backtest_run_uuid = (
                        UUID(effective_backtest_run_id)
                        if isinstance(effective_backtest_run_id, str)
                        else effective_backtest_run_id
                    )
                    qual_id = await alert_repo.store_early_disqualification(
                        alert_id, reason, backtest_run_uuid
                    )
                    await self._publish_disqualified(
                        event,
                        reason=reason,
                        result=None,
                    )
                    _record_outcome("skip", reason)
                    return {
                        "action": "disqualified",
                        "reason": reason,
                        "qualification_tags": [],
                        "trade_alert_qualification_id": str(qual_id),
                    }

        # =======================================================================
        # DAILY LOSS CIRCUIT BREAKER
        # Blocks new trades when combined P&L (realized + unrealized) exceeds
        # the daily limit. The monitoring service handles closing open trades;
        # this check prevents opening NEW trades on top of existing losses.
        # Uses effective state: post-backtest uses backtest results + live.
        # =======================================================================
        daily_loss_limit = settings.management.daily_loss_limit
        if daily_loss_limit is not None:
            from repositories import Repositories

            # Determine today_start
            tz = pytz.timezone(profile_config_service.system_config.get("timezone", TIMEZONE_PT))
            if event.time_context and event.time_context.current_time:
                current_time = event.time_context.current_time
            else:
                current_time = datetime.now(tz)
            from utils.time import session_range_utc, trading_date_for

            today_start, _ = session_range_utc(trading_date_for(current_time))

            backtest_run_uuid = (
                UUID(effective_backtest_run_id)
                if isinstance(effective_backtest_run_id, str)
                else effective_backtest_run_id
            )

            # Session-based DLL (3PM PT): all trades closed this session + all open trades.
            # Cross-ticker, includes carryover.
            repos = Repositories(db_pool)
            realized_pnl = await repos.trades.get_daily_realized_pnl(today_start, backtest_run_uuid)

            alert_price = event.price or 0.0
            open_trades = await repos.trades.get_open_trades_by_ticker(
                ticker=position_ticker, backtest_run_id=backtest_run_uuid
            )
            combined_pnl = await repos.trades.get_daily_combined_pnl(
                today_start=today_start,
                open_trades=open_trades,
                current_price=alert_price,
                ticker=position_ticker,
                realized_pnl=realized_pnl,
            )

            effective_limit = daily_loss_limit * CB_ENTRY_BUFFER_FACTOR
            if combined_pnl <= -effective_limit:
                reason = "daily_loss_limit_reached"
                log_info(
                    f"TradeAlertDisqualifiedEvent: {reason} "
                    f"(combined=${abs(combined_pnl):.0f}, "
                    f"limit=${daily_loss_limit:.0f}, "
                    f"buffer=10%) | {event.message}",
                    "⏭️",
                )
                alert_id = (
                    UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
                )
                qual_id = await alert_repo.store_early_disqualification(
                    alert_id, reason, backtest_run_uuid
                )
                await self._publish_disqualified(event, reason=reason, result=None)
                _record_outcome("skip", reason)
                return {
                    "action": "disqualified",
                    "reason": reason,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": str(qual_id),
                }

        try:
            alert_ticker = event.ticker
            current_price = event.price or 0.0

            # Context lookups (levels, zones, conditions) use the POSITION ticker
            # because context data is stored/loaded for the traded instrument (e.g. MES),
            # not the alert source (e.g. SPX). The alert may come from SPX but we
            # evaluate proximity against MES levels.
            context_ticker = position_ticker

            # =======================================================================
            # SKIP QUALIFICATION FAST PATH (multi-day backtest optimization)
            # Preserves: source/ticker validation (done above), max_open_contracts gating,
            #            allowed_windows gating
            # Skips: level proximity scoring, zone scoring, momentum/conditions scoring
            # =======================================================================
            if event.skip_qualification:
                # Minimal gating: check max_open_contracts + allowed_windows
                gating_context = await self._build_gating_context(
                    event=event,
                    settings=settings,
                    system_config=profile_config_service.system_config,
                    db_pool=db_pool,
                    ticker=context_ticker,
                )

                # Check allowed trading windows
                if gating_context.allowed_windows:
                    ct = gating_context.current_time
                    current_minutes = ct.hour * 60 + ct.minute
                    in_window = any(
                        start <= current_minutes <= end
                        for start, end in gating_context.allowed_windows
                    )
                    if not in_window:
                        hh, mm = divmod(current_minutes, 60)
                        reason = f"outside_allowed_window:{hh:02d}:{mm:02d}"
                        alert_id = (
                            UUID(event.alert_id)
                            if isinstance(event.alert_id, str)
                            else event.alert_id
                        )
                        backtest_run_uuid = (
                            UUID(effective_backtest_run_id)
                            if isinstance(effective_backtest_run_id, str)
                            else effective_backtest_run_id
                        )
                        qual_id = await alert_repo.store_early_disqualification(
                            alert_id, reason, backtest_run_uuid
                        )
                        await self._publish_disqualified(event, reason, None)
                        _record_outcome("skip", reason)
                        return {
                            "action": "disqualified",
                            "reason": reason,
                            "qualification_tags": [],
                            "trade_alert_qualification_id": str(qual_id),
                        }

                # Unified RTH + overnight (mirrors qualifier Stage 9): opposing
                # contracts are freed by the direction-change close before the open,
                # so only SAME-direction contracts count against the cap. The cap
                # and the skip-reason label are the only RTH/overnight differences.
                same_dir_contracts = (
                    gating_context.open_contracts - gating_context.opposing_contracts
                )
                available_contracts = gating_context.max_open_contracts - same_dir_contracts
                if available_contracts <= 0:
                    _cap_label = (
                        "exceeds_overnight_margin_reqts"
                        if gating_context.is_overnight
                        else "max_contracts_reached"
                    )
                    reason = (
                        f"{_cap_label}: {same_dir_contracts}/{gating_context.max_open_contracts}"
                    )
                    alert_id = (
                        UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
                    )
                    backtest_run_uuid = (
                        UUID(effective_backtest_run_id)
                        if isinstance(effective_backtest_run_id, str)
                        else effective_backtest_run_id
                    )
                    qual_id = await alert_repo.store_early_disqualification(
                        alert_id, reason, backtest_run_uuid
                    )
                    await self._publish_disqualified(event, reason, None)
                    _record_outcome("skip", reason)
                    return {
                        "action": "disqualified",
                        "reason": reason,
                        "qualification_tags": [],
                        "trade_alert_qualification_id": str(qual_id),
                    }

                # Compute adjusted quantity if partial room available
                adjusted_quantity: int | None = None
                if available_contracts < gating_context.position_quantity:
                    adjusted_quantity = available_contracts

                # Store minimal qualification record
                alert_id = (
                    UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
                )
                from services.trading._qualification import TradeAlertQualificationResult

                skip_result = TradeAlertQualificationResult(
                    action="trade",
                    tags=[],
                    adjusted_quantity=adjusted_quantity,
                )
                qual_id = await alert_repo.store_qualification(
                    alert_id, skip_result, backtest_run_id=effective_backtest_run_id
                )
                await self._publish_qualified(event, [], skip_result, qual_id)
                _record_outcome("trade")
                return {
                    "action": "qualified",
                    "qualification_tags": [],
                    "trade_alert_qualification_id": str(qual_id) if qual_id else None,
                }

            # Gather levels, zones, and prices from the appropriate source
            qdata = await self._gather_qualification_data(
                event=event,
                db_pool=db_pool,
                context_ticker=context_ticker,
            )

            # Create fresh qualifier with current settings (no caching)
            qualifier = self._create_qualifier(settings, profile_config_service.system_config)

            # Build gating context for trade-decision checks (Stages 8-13)
            gating_context = await self._build_gating_context(
                event=event,
                settings=settings,
                system_config=profile_config_service.system_config,
                db_pool=db_pool,
                ticker=context_ticker,
            )

            trend_ma = await self._resolve_trend_ma(
                event, settings, context_ticker, db_pool, qdata.alert_time
            )

            result = qualifier.process(
                alert={
                    "direction": event.direction,
                    "price": current_price,
                    "source": event.source,
                    "ticker": alert_ticker,
                },
                levels=qdata.levels,
                current_price=current_price,
                fvg_zones=qdata.fvg_zones,
                market_conditions=qdata.market_conditions,
                level_ticker=context_ticker,
                gating_context=gating_context,
                alert_time=qdata.alert_time,
                price_series=qdata.price_series,
                bb_pctb_series=qdata.bb_pctb_series,
                trend_ma=trend_ma,
            )

            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            trade_alert_qualification_id = await alert_repo.store_qualification(
                alert_id, result, backtest_run_id=effective_backtest_run_id
            )

            qualification_tags = result.tags

            if result.action == "skip":
                skip_reason = result.skip_reason or "unknown"
                # Format "outside_allowed_window:HH:MM" as "HHMM alert time is outside_allowed_window"
                if skip_reason.startswith("outside_allowed_window:"):
                    time_str = skip_reason.split(":", 1)[1].replace(":", "")
                    log_reason = f"{time_str} alert time is outside_allowed_window"
                else:
                    log_reason = skip_reason
                log_info(f"TradeAlertDisqualifiedEvent: {log_reason} | {event.message}", "🚫")
                await self._publish_disqualified(event, skip_reason, result)
                _record_outcome("skip", skip_reason)
                return {
                    "action": "disqualified",
                    "reason": skip_reason,
                    "qualification_tags": qualification_tags,
                    "trade_alert_qualification_id": str(trade_alert_qualification_id)
                    if trade_alert_qualification_id
                    else None,
                }
            else:
                # Before qualifying, verify authoritative price is available.
                # Qualification uses alert price (from TradingView), but trade
                # creation uses price_provider. If that's unavailable (e.g.,
                # stale DB price in live/SIM, or ON session with no data in
                # backtest), disqualify now instead of letting _create_trade
                # raise ValueError later.
                price_provider = self.get_price_provider() if self.get_price_provider else None
                if price_provider:
                    authoritative_price = await price_provider.get_price(
                        context_ticker, event.time_context
                    )
                    if authoritative_price is None:
                        skip_reason = "no_price_available"
                        log_info(
                            f"TradeAlertDisqualifiedEvent: {skip_reason} | {event.message}",
                            "🚫",
                        )
                        await alert_repo.set_trade_skip_reason(
                            alert_id, skip_reason, effective_backtest_run_id
                        )
                        await self._publish_disqualified(event, skip_reason, result)
                        _record_outcome("skip", skip_reason)
                        return {
                            "action": "disqualified",
                            "reason": skip_reason,
                            "qualification_tags": qualification_tags,
                            "trade_alert_qualification_id": str(trade_alert_qualification_id)
                            if trade_alert_qualification_id
                            else None,
                        }

                log_info(
                    f"TradeAlertQualifiedEvent: {event.message} | action={result.action}", "✅"
                )
                await self._publish_qualified(
                    event,
                    qualification_tags,
                    result,
                    trade_alert_qualification_id,
                )
                _record_outcome(result.action)
                return {
                    "action": "qualified",
                    "qualification_tags": qualification_tags,
                    "trade_alert_qualification_id": str(trade_alert_qualification_id)
                    if trade_alert_qualification_id
                    else None,
                }

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error qualifying alert {event.alert_id}: {e}")

            await self._publish_disqualified(event, f"qualification_error: {e}", None)

            from services.tts_service import notify_trade_error

            await notify_trade_error(
                source=event.source,
                error_msg=str(e),
                alert_id=event.alert_id,
            )

            return {
                "action": "error",
                "reason": f"qualification_error: {e}",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

    async def _publish_qualified(
        self,
        event: TradeAlertStoredEvent,
        tags: list[str],
        result: Optional[TradeAlertQualificationResult],
        trade_alert_qualification_id: Optional[UUID] = None,
    ) -> None:
        """Publish TradeAlertQualifiedEvent."""
        await get_event_bus().publish(
            "TradeAlertQualifiedEvent",
            TradeAlertQualifiedEvent(
                alert_id=event.alert_id,
                ticker=event.ticker,
                source=event.source,
                message=event.message,
                direction=event.direction,
                price=event.price,
                icons=event.icons,
                timestamp=datetime.now(pytz.UTC),
                trade_alert_qualification_id=str(trade_alert_qualification_id)
                if trade_alert_qualification_id
                else None,
                qualification_details=cast(dict[str, JsonValue], result.to_dict())
                if result
                else None,
                qualification_tags=tags,
                trade_opened=False,
                trade_id=None,
                time_context=event.time_context,
                backtest_run_id=event.backtest_run_id,
                metadata=event.metadata,
            ),
        )

    async def _publish_disqualified(
        self,
        event: TradeAlertStoredEvent,
        reason: str,
        result: Optional[TradeAlertQualificationResult],
    ) -> None:
        """Publish TradeAlertDisqualifiedEvent."""
        await get_event_bus().publish(
            "TradeAlertDisqualifiedEvent",
            TradeAlertDisqualifiedEvent(
                alert_id=event.alert_id,
                ticker=event.ticker,
                source=event.source,
                message=event.message,
                direction=event.direction,
                price=event.price,
                icons=event.icons,
                timestamp=datetime.now(pytz.UTC),
                disqualification_reason=reason,
                qualification_details=cast(dict[str, JsonValue], result.to_dict())
                if result
                else None,
                time_context=event.time_context,
                backtest_run_id=event.backtest_run_id,
            ),
        )

    async def _gather_qualification_data(
        self,
        event: TradeAlertStoredEvent,
        db_pool: asyncpg.Pool,
        context_ticker: str,
    ) -> QualificationData:
        """Gather levels, zones, and prices for qualification.

        Both backtest (TimeContext) and live (DB) paths produce the same
        QualificationData structure. This typed contract prevents drift —
        mypy catches missing fields if one path is updated without the other.
        """
        price_series: Optional[list[tuple[datetime, float]]] = None
        alert_time_val: Optional[datetime] = None

        if event.time_context:
            levels = event.time_context.get_levels(context_ticker)
            from services.trading._zone_health_tracker import get_excluded_zone_ids

            fvg_zones = cast(
                list[FVGZoneDict],
                event.time_context.get_active_zones(
                    context_ticker, excluded_ids=get_excluded_zone_ids(context_ticker)
                ),
            )
            price_series = event.time_context.prices
            alert_time_val = event.time_context.current_time
            bb_pctb_series: Optional[list[tuple[datetime, float]]] = (
                event.time_context.bb_pctb or None
            )
        else:
            level_repo = LevelRepository(db_pool)
            zone_repo = ZoneRepository(db_pool)
            levels = await level_repo.get_levels_as_dict(context_ticker)

            # Inject computed daily MAs into levels (live mode)
            from context.time import _load_daily_closes, compute_daily_ma_levels

            from datetime import timedelta

            from utils.time import session_start_pt, today_pt

            today = today_pt()
            pt_tz = pytz.timezone(TIMEZONE_PT)
            daily_closes = await _load_daily_closes(db_pool, context_ticker, today, pt_tz)
            if daily_closes:
                session_start = session_start_pt(today)
                daily_ma_levels = compute_daily_ma_levels(
                    daily_closes, session_start, context_ticker
                )
                for ma_level in daily_ma_levels:
                    levels[ma_level["name"]] = LevelLookupDict(
                        price=ma_level["price"],
                        display_name=ma_level["display_name"] or ma_level["name"],
                        created_at=ma_level["timestamp"],
                        ticker=context_ticker,
                    )

            zones = await zone_repo.get_current_zones(context_ticker)
            fvg_zones = [
                {
                    "direction": z["direction"],
                    "top": float(z["top"]),
                    "bottom": float(z["bottom"]),
                    "created_at": z.get("timestamp"),
                    "tvid": z.get("tvid"),
                }
                for z in zones
            ]
            price_repo = PriceRepository(db_pool)

            yesterday = today - timedelta(days=1)
            yesterday_rows = await price_repo.get_prices_for_date(context_ticker, yesterday)
            today_rows = await price_repo.get_prices_for_date(context_ticker, today)
            price_series = [(row["timestamp"], row["price"]) for row in yesterday_rows] + [
                (row["timestamp"], row["price"]) for row in today_rows
            ]
            alert_time_val = event.timestamp

            if alert_time_val and price_series:
                from utils.time import filter_ticks_rth

                price_series = filter_ticks_rth(price_series, alert_time_val)

            # BB %B for trend gate (live path)
            bb_pctb_series = None
            if alert_time_val:
                from repositories.indicators import IndicatorRepository

                indicator_repo = IndicatorRepository(db_pool)
                bb_rows = await indicator_repo.get_recent(
                    context_ticker, "bb_pctb_5m_20_2", alert_time_val, 30
                )
                if bb_rows:
                    bb_pctb_series = list(reversed(bb_rows))

        return QualificationData(
            levels=levels,
            fvg_zones=fvg_zones,
            price_series=price_series,
            alert_time=alert_time_val,
            market_conditions=None,
            bb_pctb_series=bb_pctb_series,
        )

    async def _resolve_trend_ma(
        self,
        event: TradeAlertStoredEvent,
        settings: ProfileSettings,
        context_ticker: str,
        db_pool: asyncpg.Pool,
        alert_time: Optional[datetime],
    ) -> Optional[float]:
        """HTF moving average at alert_time for the trend-filter gate.

        None when the gate is disabled, the source is not FVGREV (the gate's only
        scope — skip the resolution rather than discard it), or data is insufficient.
        Computed on rollover-adjusted CONTINUOUS prices, no look-ahead. Backtest
        uses TimeContext's offset-adjusted prices (parity-safe for ≥5m TFs); live
        uses PriceFetchService.get_continuous_prices.
        """
        cfg = settings.qualification.gates.trend_filter
        if not cfg.enabled or event.source != "FVGREV":
            return None
        tf = cfg.timeframe
        period = cfg.ma_period
        use_sma = cfg.ma_type == "sma"

        if event.time_context:
            if use_sma:
                return event.time_context.get_computed_sma(context_ticker, tf, period)
            return event.time_context.get_computed_ema(context_ticker, tf, period)

        if not alert_time:
            return None
        import math
        from bisect import bisect_right

        from services.price_fetch_service import PriceFetchService
        from utils.indicators import (
            build_candles_from_ticks,
            compute_ema,
            compute_sma,
            parse_timeframe_minutes,
        )
        from utils.time import today_pt

        minutes = parse_timeframe_minutes(tf)
        warmup_days = max(10, math.ceil(period * minutes / (60 * 18)) + 3)
        pfs = PriceFetchService(lambda: db_pool)
        prices = await pfs.get_continuous_prices(
            context_ticker, today_pt(), TIMEZONE_PT, warmup_days=warmup_days
        )
        if not prices:
            return None
        candles = build_candles_from_ticks(prices, minutes)
        if not candles:
            return None
        closes = [c for _, c in candles]
        ma_series = compute_sma(closes, period) if use_sma else compute_ema(closes, period)
        times = [t for t, _ in candles]
        idx = bisect_right(times, alert_time) - 1  # last CLOSED HTF bar (no look-ahead)
        if 0 <= idx < len(ma_series) and ma_series[idx] is not None:
            return ma_series[idx]
        return None

    async def _build_gating_context(
        self,
        event: TradeAlertStoredEvent,
        settings: ProfileSettings,
        system_config: SystemConfigDict,
        db_pool: asyncpg.Pool | None,
        ticker: str,
    ) -> TradeGatingContext:
        """
        Build TradeGatingContext for trade gating checks.

        Fetches external state (open trade count, system settings, current price)
        and packages it with profile/system config for the qualifier.
        """
        from repositories import Repositories
        from services.trading._qualification import TradeGatingContext

        is_backtest = bool(event.backtest_run_id)
        timezone = system_config.get("timezone", TIMEZONE_PT)
        tz = pytz.timezone(timezone)

        if event.time_context and event.time_context.current_time:
            current_time = event.time_context.current_time
        else:
            current_time = datetime.now(tz)

        open_contracts = 0
        opposing_contracts = 0
        if db_pool:
            repos = Repositories(db_pool)
            backtest_run_uuid = (
                UUID(event.backtest_run_id) if is_backtest and event.backtest_run_id else None
            )
            open_trades = await repos.trades.get_open_trades_by_ticker(
                backtest_run_id=backtest_run_uuid,
            )
            open_contracts = sum(int(t.get("initial_quantity") or 1) for t in open_trades)

            # Count opposing contracts the direction-change will ACTUALLY free —
            # i.e. only those whose source this opener is allowed to close per the
            # close-matrix (own source always; others per `closes_<other>`). A
            # manual/non-trade-opening or un-closeable opposing trade is NOT freed
            # (it coexists, or the open yields), so it must NOT be credited against
            # the margin cap. `closeable=None` (manual/unknown opener) closes all.
            if event.direction and open_trades:
                from repositories.trades import _normalize_direction
                from services.trading._dir_change_filter import closeable_opposing_sources

                alert_trade_dir = _normalize_direction(event.direction)
                closeable = closeable_opposing_sources(
                    event.source, settings.qualification.alert_types
                )
                opposing_contracts = sum(
                    int(t.get("initial_quantity") or 1)
                    for t in open_trades
                    if t.get("direction") != alert_trade_dir
                    and (closeable is None or t.get("alert_source") in closeable)
                )

        # Last entry time during RTH (always pass, including backtests)
        last_entry_time_during_rth: Optional[str] = settings.management.last_entry_time_during_rth

        allowed_windows_minutes: list[tuple[int, int]] = []
        alert_type_key = _get_alert_type_key(event.source)
        if alert_type_key:
            alert_type_cfg = getattr(settings.qualification.alert_types, alert_type_key, None)
            if alert_type_cfg and alert_type_cfg.allowed_windows:
                for w in alert_type_cfg.allowed_windows:
                    if not w.enabled:
                        continue
                    s_parts = w.start.split(":")
                    e_parts = w.end.split(":")
                    allowed_windows_minutes.append(
                        (
                            int(s_parts[0]) * 60 + int(s_parts[1]),
                            int(e_parts[0]) * 60 + int(e_parts[1]),
                        )
                    )

        # During extended hours, use overnight limit if set (margin constraint)
        max_open_contracts = settings.management.max_open_contracts_rth
        is_overnight = False
        if settings.management.allow_opening_trades_during_extended_hours:
            in_rth = is_market_open(ticker, current_time, allow_extended_hours=False)
            if not in_rth and settings.management.max_open_contracts_overnight is not None:
                max_open_contracts = settings.management.max_open_contracts_overnight
                is_overnight = True

        return TradeGatingContext(
            current_time=current_time,
            open_contracts=open_contracts,
            max_open_contracts=max_open_contracts,
            position_quantity=settings.position.quantity,
            last_entry_time_during_rth=last_entry_time_during_rth,
            system_timezone=timezone,
            opposing_contracts=opposing_contracts,
            is_overnight=is_overnight,
            allow_opening_trades_during_extended_hours=settings.management.allow_opening_trades_during_extended_hours,
            extended_hours_start=settings.management.extended_hours_start,
            allowed_windows=allowed_windows_minutes,
        )


class TradeOpeningSubscriber:
    """
    Thin dispatcher: opens trades from qualified alerts.

    Subscribes to: TradeAlertQualifiedEvent

    All trade gating logic (market hours, max trades, etc.) has been
    consolidated into the qualification pipeline (Stages 8-12). This
    subscriber simply dispatches based on the qualification action.
    """

    def __init__(
        self,
        get_trading_engine: Callable[[], TradeService | None],
        get_profile_config_service: Callable[[], ProfileConfigService | None],
        get_db_pool: Callable[[], asyncpg.Pool | None],
    ):
        self.get_trading_engine = get_trading_engine
        self.get_profile_config_service = get_profile_config_service
        self.get_db_pool = get_db_pool

    async def handle(
        self,
        event: TradeAlertQualifiedEvent,
        skip_late_entry_check: bool = False,
        time_context: Optional[TimeContext] = None,
        account_name: Optional[str] = None,
        backtest_run_id: Optional[str] = None,
        position_config: Optional[PositionSettings] = None,
    ) -> TradeOpeningHandlerResultDict:
        """
        Dispatch a qualified alert to open a trade.

        Args:
            event: Qualified trade alert event
            skip_late_entry_check: Unused (kept for API compatibility)
            time_context: For backtesting - provides time context
            account_name: Account to use (e.g., "Backtest")
            backtest_run_id: ID of backtest run if applicable
            position_config: Position settings (ticker, quantity) - validated Pydantic model

        Returns:
            Dict with trade result for callers that need synchronous processing
            (e.g., backtester). Event bus ignores return value.
        """
        ticker = event.ticker
        alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id

        # A confirmed HTF mean-reversion alert shares the TTS-only LRCTAG /
        # HTFPVTSWP source but carries `metadata.htf_mean_reversion`; that signal
        # lets it through the TTS-only gate (raw tags never reach here — the
        # qualifier only publishes a qualified event for confirmed reversals).
        _md = safe_jsonb(event.metadata)
        _is_confirmed_rev = bool(_md and _md.get("htf_mean_reversion"))

        # Defense-in-depth: qualifier should have short-circuited TTS-only sources.
        if event.source in TTS_ONLY_SOURCES and not _is_confirmed_rev:
            log_warning(
                f"TradeOpeningSubscriber received TTS-only source {event.source}; refusing to open."
            )
            return {"action": "skip", "reason": "tts_only", "trade": None}

        effective_backtest_run_id = event.backtest_run_id or backtest_run_id
        effective_time_context = event.time_context or time_context
        is_backtest = bool(effective_backtest_run_id)

        trading_engine = self.get_trading_engine()
        if not trading_engine:
            log_debug("TradeOpeningSubscriber: No trading engine available")
            await self._set_skip_reason(alert_id, "no_trading_engine", effective_backtest_run_id)
            return {
                "action": "skip",
                "reason": "no_trading_engine",
                "trade": None,
            }

        try:
            settings: Optional[ProfileSettings] = None
            profile_config_service = self.get_profile_config_service()
            if profile_config_service:
                try:
                    settings = await profile_config_service.get_profile_settings()
                except ProfileValidationError as e:
                    log_warning(f"Failed to load profile settings for trade opening: {e}")

            alert_data: ParsedTradeAlertDict = {
                "ticker": ticker,
                "source": event.source,
                "message": event.message,
                "direction": event.direction,
                "price": event.price,
                "icons": event.icons,
                "metadata": event.metadata,
            }

            trade_alert_qualification_id = (
                UUID(event.trade_alert_qualification_id)
                if event.trade_alert_qualification_id
                else None
            )

            qualification_result = None
            if event.qualification_details:
                from services.trading._qualification import TradeAlertQualificationResult

                qd = event.qualification_details
                adj_q_raw = qd.get("adjusted_quantity")
                adj_q = int(adj_q_raw) if isinstance(adj_q_raw, (int, float)) else None
                qualification_result = TradeAlertQualificationResult(
                    action=str(qd.get("action", "trade")),
                    tags=cast(list[str], qd.get("tags", [])),
                    skip_reason=cast(Optional[str], qd.get("skip_reason")),
                    nearest_support=cast(Optional[NearestLevelDict], qd.get("nearest_support")),
                    nearest_resistance=cast(
                        Optional[NearestLevelDict], qd.get("nearest_resistance")
                    ),
                    adjusted_quantity=adj_q,
                )

            effective_account = account_name or ("Backtest" if is_backtest else None)
            effective_position_config = position_config
            effective_exit_settings: ExitSettings | None = None
            # No per-source exit override injection: each trade-opening source
            # owns its full exit_settings (TP/stop/stale). extra_exit_settings
            # stays None — kept only for the BBREV-style API shape.
            extra_exit_override: dict[str, object] | None = None
            if settings:
                if effective_position_config is None:
                    effective_position_config = settings.position
                # Resolve the firing source's own exit settings directly. Each
                # trade-opening source (FVGREV, FVGCBO, LRCTAG, HTFPVTSWP) is a
                # peer under qualification.alert_types carrying its own
                # ExitSettings — one resolver, no per-source branch. No global
                # template, no override merge.
                _src_exits = settings.qualification.alert_types.exit_settings_for_source(
                    event.source
                )
                if _src_exits is not None:
                    effective_exit_settings = _src_exits

            from utils.time import is_inside_window

            gated = bool(_md and _md.get("gated"))

            # A gated alert carries the indicator's own "would have blocked this"
            # verdict (metadata.gated, the on-chart yellow triangle). Backtests have
            # no operator to approve, so skip gated alerts when the profile disallows
            # them (default) — the realistic mirror of live, where a gated alert needs
            # approval before it can open. Flip the flag off to open gated alerts and
            # measure their quality (gated-vs-ungated A/B).
            if (
                is_backtest
                and gated
                and settings is not None
                and settings.management.disallow_gated_trade_alerts
            ):
                await self._set_skip_reason(alert_id, "indicator_gated", effective_backtest_run_id)
                return {"action": "skip", "reason": "indicator_gated", "trade": None}

            in_approval_window = (
                not is_backtest
                and settings is not None
                and settings.management.approval_window is not None
                and is_inside_window(settings.management.approval_window)
            )
            # Live: a gated alert always requires operator approval, independent of
            # the approval_window time gate.
            gated_requires_approval = gated and not is_backtest

            # Directional bias (live-only): the favored side trades automatically;
            # the counter side is held for approval or blocked outright. A block is
            # the one skip worth a heads-up — it means this setting is on and a
            # trade *would* have opened, so the operator may want to turn it off.
            bias = settings.management.directional_bias if settings is not None else None
            bias_policy = None
            if bias is not None and bias.enabled and not is_backtest:
                side = "long" if (event.direction or "bullish") in ("bullish", "long") else "short"
                bias_policy = bias.long if side == "long" else bias.short

            if bias_policy == "block":
                await self._set_skip_reason(alert_id, "counter_bias", effective_backtest_run_id)
                await self._announce_directional_bias_block(ticker, event.direction, event.source)
                return {"action": "skip", "reason": "counter_bias", "trade": None}

            bias_requires_approval = bias_policy == "approval"

            approval_reasons: list[str] = []
            if in_approval_window:
                approval_reasons.append("window")
            if bias_requires_approval:
                approval_reasons.append("bias")
            if gated_requires_approval:
                approval_reasons.append("gated")
            approval_window_end = (
                settings.management.approval_window.end
                if in_approval_window and settings and settings.management.approval_window
                else None
            )

            if approval_reasons:
                result = await trading_engine.create_limit_order_for_approval_required_trade_alert(
                    alert_id=alert_id,
                    alert=alert_data,
                    trade_alert_qualification_id=trade_alert_qualification_id,
                    qualification_tags=event.qualification_tags,
                    qualification_result=qualification_result,
                    account_name=effective_account,
                    position_config=effective_position_config,
                    exit_settings_config=effective_exit_settings,
                    extra_exit_settings=extra_exit_override,
                    approval_reasons=approval_reasons,
                    approval_window_end=approval_window_end,
                )
            else:
                result = await trading_engine.create_market_order_for_trade_alert(
                    alert_id=alert_id,
                    alert=alert_data,
                    trade_alert_qualification_id=trade_alert_qualification_id,
                    qualification_tags=event.qualification_tags,
                    qualification_result=qualification_result,
                    account_name=effective_account,
                    time_context=effective_time_context,
                    backtest_run_id=effective_backtest_run_id,
                    position_config=effective_position_config,
                    exit_settings_config=effective_exit_settings,
                    extra_exit_settings=extra_exit_override,
                )

            result_action = result.get("action", "opened")
            if result_action == "opened":
                log_debug(f"Trade opened from alert {event.alert_id}: {result.get('trade_id')}")
            elif result_action == "pending":
                log_debug(
                    f"Pending order created from alert {event.alert_id}: {result.get('trade_id')}"
                )
            elif result_action == "no_price_available":
                log_debug(f"Trade skipped for alert {event.alert_id}: no price data available")
                await self._set_skip_reason(
                    alert_id, "no_price_available", effective_backtest_run_id
                )
            else:
                log_debug(f"Trade not opened for alert {event.alert_id}: {result.get('reason')}")
                reason = result.get("reason") or result_action
                await self._set_skip_reason(alert_id, reason, effective_backtest_run_id)

            return {
                "action": result_action,
                "reason": result.get("reason"),
                "trade": result.get("trade"),
            }

        except Exception as e:  # noqa: BLE001 - event handler boundary
            import traceback

            log_error(
                f"Error opening trade from alert {event.alert_id}: {e}\n{traceback.format_exc()}"
            )
            await self._set_skip_reason(
                alert_id, f"trade_open_error: {e}", effective_backtest_run_id
            )

            from services.tts_service import notify_trade_error

            await notify_trade_error(
                source=event.source,
                error_msg=str(e),
                alert_id=event.alert_id,
            )

            return {
                "action": "error",
                "reason": f"trade_open_error: {e}",
                "trade": None,
            }

    async def _set_skip_reason(
        self,
        alert_id: UUID,
        reason: str,
        effective_backtest_run_id: Optional[str],
    ) -> None:
        """Persist trade_skip_reason on a qualification record when trade opening fails."""
        try:
            from repositories.alerts import AlertRepository

            db_pool = self.get_db_pool()
            if not db_pool:
                log_warning(f"Cannot set trade_skip_reason (no db_pool): {reason}")
                return
            alert_repo = AlertRepository(db_pool)
            backtest_run_uuid = (
                UUID(effective_backtest_run_id) if effective_backtest_run_id else None
            )
            await alert_repo.set_trade_skip_reason(alert_id, reason, backtest_run_uuid)
        except Exception as e:  # noqa: BLE001 - best-effort, don't crash handler
            log_warning(f"Failed to set trade_skip_reason for alert {alert_id}: {e}")

    async def _announce_directional_bias_block(
        self,
        ticker: str,
        direction: Optional[str],
        source: Optional[str],
    ) -> None:
        """TTS + push heads-up when directional bias blocks a would-be trade.

        Only directional-bias blocks announce — every other skip stays silent
        (not actionable in the moment). This one tells the operator the setting
        is on and a trade would have opened, so they can turn it off if their
        read has changed. Live-only — the caller is already past the
        not-backtest guard.
        """
        from utils.tts_formatters import (
            format_directional_bias_block_for_push,
            format_directional_bias_block_for_tts,
        )

        try:
            from services.tts_preferences import tts_enabled
            from services.tts_service import announce

            if await tts_enabled("tts_trade_opens", ticker):
                announce(
                    format_directional_bias_block_for_tts(ticker, direction, source),
                    icons="⚠",
                )
        except Exception:  # noqa: BLE001 - TTS must never break the skip path
            log_error("Failed to announce directional-bias block (TTS)")

        try:
            from services.pushover_service import send_push

            await send_push(
                "Trade Blocked — Directional Bias",
                format_directional_bias_block_for_push(ticker, direction, source),
                channel="trades",
            )
        except Exception:  # noqa: BLE001 - push must never break the skip path
            log_error("Failed to send directional-bias block push")


def register_alert_subscribers(
    event_bus: EventBus,
    get_db_pool: Callable[[], asyncpg.Pool | None],
    get_profile_config_service: Callable[[], ProfileConfigService | None],
    get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
    get_price_provider: Optional[Callable[[], PriceProvider | None]] = None,
) -> None:
    qualifier = AlertQualifierSubscriber(
        get_db_pool=get_db_pool,
        get_profile_config_service=get_profile_config_service,
        get_price_provider=get_price_provider,
    )
    event_bus.subscribe("TradeAlertStoredEvent", qualifier.handle)

    if get_trading_engine is not None:
        opener = TradeOpeningSubscriber(
            get_trading_engine=get_trading_engine,
            get_profile_config_service=get_profile_config_service,
            get_db_pool=get_db_pool,
        )
        event_bus.subscribe("TradeAlertQualifiedEvent", opener.handle)

    log_info("Alert subscribers registered")
