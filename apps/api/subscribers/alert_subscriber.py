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

import json
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Callable, Optional, cast
from uuid import UUID

import asyncpg
import pytz

from constants.market import CB_ENTRY_BUFFER_FACTOR, TIMEZONE_PT
from utils.instruments import is_market_open, round_price_for_ticker
from domain.types import (
    ExitSettingsDict,
    FVGZoneDict,
    JsonValue,
    LevelLookupDict,
    MarketConditionsDict,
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
    LevelCongestionGateSettings,
    OpposingConvictionGateSettings,
    PositionSettings,
    ProfileSettings,
)
from utils.indicators import ConvictionFadingDetail
from services.data_availability import (
    ALERT_TYPE_TO_SOURCES,
    TTS_ONLY_SOURCES,
    _build_usable_alert_pairs,
)
from services.profile_config import ProfileValidationError
from utils.logger import log_debug, log_info, log_error, log_warning

# Reverse mapping: source code → alert type config key (e.g., "REV" → "rev", "REVM" → "rev")
_SOURCE_TO_ALERT_TYPE: dict[str, str] = {
    source: alert_type
    for alert_type, sources in ALERT_TYPE_TO_SOURCES.items()
    for source in sources
}

# SPX 0DTE alert sources — qualify as "trade" but skip auto-execution
_SPX_0DTE_SOURCES = frozenset({"BBREV_CROSS_SPX", "BBREV_DIV_SPX"})


def _get_alert_type_key(source: str) -> str | None:
    """Map a source code to its alert type config key, handling BBREV variants."""
    from constants.market import is_bbrev_source

    result = _SOURCE_TO_ALERT_TYPE.get(source)
    if result is None and is_bbrev_source(source):
        return "bbrev"
    return result


# Minimum body ratio for REV direction_change exits (Phase 15B).
# Full-bodied candles (≥70%) have 32.7% WR / +49 avg P&L vs losses below 70%.
# Pinbars exempt — their signal is the rejection tail, not body.
_REV_EXIT_MIN_BODY_RATIO = 0.70


def _rev_candle_passes_body_gate(message: str) -> bool:
    """Check if a REV alert's signal candle meets the body ratio threshold.

    Parses OHLC from the pipe-delimited tv_alert_message (fields 7-10 in new format).
    Pinbar patterns are always allowed (body ratio is irrelevant for rejection candles).
    Returns True if the gate passes (allow the exit), False to block.
    """
    parts = message.split("|")
    if len(parts) < 11:
        return True  # Old format — no OHLC data, allow by default

    pattern = parts[4] if len(parts) > 4 else ""
    if "Pinbar" in pattern:
        return True  # Pinbars exempt — small body is the pattern
    if "Multi-Candle Reversal" in pattern:
        return False  # Worst-performing pattern (-531 pts), block DC exits

    try:
        candle_open = float(parts[6])
        candle_high = float(parts[7])
        candle_low = float(parts[8])
        candle_close = float(parts[9])
    except (ValueError, IndexError):
        return True  # Can't parse — allow by default

    candle_range = candle_high - candle_low
    if candle_range <= 0:
        return True

    body_ratio = abs(candle_close - candle_open) / candle_range
    return body_ratio >= _REV_EXIT_MIN_BODY_RATIO


def _power_candle_passes_body_gate(message: str) -> bool:
    """Check if a PWR/ORB alert's signal candle meets the body ratio threshold.

    PWR/ORB payload (v0.20) after TVID:
      SRC|TVID|TICKER|DIR|RM|BM|TR|DISP|O|H|L|C|ORB_WIN|VREV_GAP
      indexes: 0   1    2     3   4  5  6  7   8 9 10 11  12       13
    Reuses the REV threshold (0.70) for consistency. The Pine detector already
    encodes body/tail gates on the detection side; this is a secondary filter
    to keep the exit behavior symmetric with REV's body-ratio gate.
    """
    parts = message.split("|")
    if len(parts) < 12:
        return True  # Unexpected format — allow by default
    try:
        candle_open = float(parts[8])
        candle_high = float(parts[9])
        candle_low = float(parts[10])
        candle_close = float(parts[11])
    except (ValueError, IndexError):
        return True
    candle_range = candle_high - candle_low
    if candle_range <= 0:
        return True
    body_ratio = abs(candle_close - candle_open) / candle_range
    return body_ratio >= _REV_EXIT_MIN_BODY_RATIO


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

        # VREV/RCLM are stored for TTS only — record skip and stop before any
        # profile lookup or gate runs.
        if event.source in TTS_ONLY_SOURCES:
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
        # SPX 0DTE ALERTS (BBREV_CROSS / BBREV_DIV)
        # First-class trade alerts for manual SPX options execution.
        # Qualify with action="trade" (shows "Trade" badge) but TradeOpeningSubscriber
        # skips auto-execution for these sources.
        # =======================================================================
        if event.source in _SPX_0DTE_SOURCES:
            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            from services.trading._qualification import TradeAlertQualificationResult

            spx_result = TradeAlertQualificationResult(
                action="trade",
                tags=["spx_0dte_manual"],
            )
            qual_id = await alert_repo.store_qualification(
                alert_id, spx_result, backtest_run_id=effective_backtest_run_id
            )
            await self._publish_qualified(event, ["spx_0dte_manual"], spx_result, qual_id)
            _record_outcome("trade")
            log_info(f"SPX 0DTE alert qualified: {event.source} {event.direction} at {event.price}")
            return {
                "action": "qualified",
                "qualification_tags": ["spx_0dte_manual"],
                "trade_alert_qualification_id": str(qual_id) if qual_id else None,
            }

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
        # REV-family alerts that fail source/ticker or window checks still
        # flow through as exit_only so they can close opposing trades.
        exit_only_reason: str | None = None
        from constants.market import REV_FAMILY, is_bbrev_source

        if alert_pair not in usable_pairs:
            # Distinguish "alert type disabled" from "actual ticker mismatch"
            known_sources = {s for codes in ALERT_TYPE_TO_SOURCES.values() for s in codes}
            if event.source not in known_sources and not is_bbrev_source(event.source):
                reason = f"unknown_alert_source: {event.source}"
            elif event.ticker != position_ticker:
                reason = f"alert_ticker_mismatch: {event.ticker} (expected {position_ticker})"
            elif is_bbrev_source(event.source):
                bbrev_cfg = settings.qualification.alert_types.bbrev
                if not bbrev_cfg.enabled:
                    reason = f"alert_type_disabled: {event.source}"
                else:
                    reason = (
                        f"bbrev_source_mismatch: {event.source} (profile uses {bbrev_cfg.source})"
                    )
            else:
                reason = f"alert_type_disabled: {event.source}"

            # REV-family with disabled alert type: route as exit_only instead of disqualifying
            if event.source in REV_FAMILY and reason.startswith("alert_type_disabled"):
                log_debug(f"REV alert type disabled, routing as exit_only: {event.source}")
                exit_only_reason = reason
            else:
                log_debug(
                    f"Skipping alert {event.alert_id}: {alert_pair} "
                    f"not in profile's configured pairs: {usable_pairs}"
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
        # REV-family alerts outside windows route as exit_only.
        # =======================================================================
        if not exit_only_reason:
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

                            if event.source in REV_FAMILY:
                                # Check quality bypass: high-scoring REVs can trade
                                # outside windows
                                bypass_threshold = alert_type_cfg.quality_bypass_window_threshold
                                candles = (
                                    event.time_context.get_candles_5m()
                                    if event.time_context
                                    else []
                                )
                                if bypass_threshold is not None and candles:
                                    from services.detection.rev_quality import (
                                        find_signal_candle,
                                        score_rev_quality,
                                    )

                                    tc = event.time_context  # narrowed: candles is non-empty
                                    alert_time = (
                                        tc.current_time if tc else None
                                    ) or event.timestamp
                                    signal, prior = find_signal_candle(candles, alert_time)
                                    if signal:
                                        quality = score_rev_quality(signal, prior)
                                        if (
                                            not quality.blocked
                                            and quality.score >= bypass_threshold
                                        ):
                                            log_debug(
                                                f"REV quality bypass: score={quality.score} "
                                                f">= threshold={bypass_threshold}, "
                                                f"allowing outside window at {hh:02d}:{mm:02d}"
                                            )
                                            # Don't set exit_only_reason — let it
                                            # proceed to normal qualification
                                        else:
                                            log_debug(
                                                f"REV outside window, quality={quality.score} "
                                                f"< threshold={bypass_threshold}, exit_only"
                                            )
                                            exit_only_reason = reason
                                    else:
                                        exit_only_reason = reason
                                else:
                                    log_debug(
                                        f"REV outside window, routing as exit_only: "
                                        f"{event.source} at {hh:02d}:{mm:02d}"
                                    )
                                    exit_only_reason = reason
                            else:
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
        # REV EXIT-ONLY FAST PATH
        # REV-family alerts that failed source/ticker or window checks are
        # routed as exit_only — they can still close opposing trades but won't
        # open a new one. Published as qualified with action="exit_only".
        # =======================================================================
        if exit_only_reason:
            from services.trading._qualification import TradeAlertQualificationResult

            exit_only_result = TradeAlertQualificationResult(
                action="exit_only",
                tags=["rev_exit_only"],
                skip_reason=exit_only_reason,
            )
            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            qual_id = await alert_repo.store_qualification(
                alert_id,
                exit_only_result,
                backtest_run_id=effective_backtest_run_id,
            )
            await self._publish_qualified(
                event,
                ["rev_exit_only"],
                exit_only_result,
                qual_id,
            )
            _record_outcome("exit_only", exit_only_reason)
            return {
                "action": "qualified",
                "qualification_tags": ["rev_exit_only"],
                "trade_alert_qualification_id": str(qual_id) if qual_id else None,
            }

        # =======================================================================
        # BBREV MIDLINE FILTER
        # Skip BBREV alerts where BB %B has already crossed the midline (0.5).
        # A bearish signal with %B < 0.5 or bullish with %B > 0.5 means the
        # reversal has played out — the signal is structurally exhausted.
        # =======================================================================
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
        # MAC SAME-DIRECTION GATING
        # MAC trades have a same-direction policy that controls when re-entry
        # in the same direction is allowed within an ON session.
        # =======================================================================
        if event.source == "MAC" and not exit_only_reason:
            from schemas.trading_profiles import MACAlertTypeConfig

            mac_cfg = settings.qualification.alert_types.mac
            if isinstance(mac_cfg, MACAlertTypeConfig):
                policy = mac_cfg.same_dir_policy
            else:
                policy = "tp_continuation"

            if policy != "any_after_exit":
                from repositories import Repositories
                from services.trading._level_tag import get_on_session_start

                tz = pytz.timezone(
                    profile_config_service.system_config.get("timezone", TIMEZONE_PT)
                )
                if event.time_context and event.time_context.current_time:
                    current_time = event.time_context.current_time.astimezone(tz)
                else:
                    current_time = datetime.now(tz)

                session_start = get_on_session_start(current_time)

                backtest_run_uuid = (
                    UUID(effective_backtest_run_id)
                    if isinstance(effective_backtest_run_id, str)
                    else effective_backtest_run_id
                )

                repos = Repositories(db_pool)
                last_mac = await repos.trades.get_last_mac_trade_in_session(
                    ticker=settings.position.ticker,
                    session_start=session_start,
                    backtest_run_id=backtest_run_uuid,
                )

                if last_mac:
                    last_dir = last_mac.get("direction")
                    alert_dir = "long" if event.direction == "bullish" else "short"

                    if last_dir == alert_dir:
                        mac_block_reason: str | None = None
                        if policy == "strict":
                            mac_block_reason = "mac_same_direction"
                        elif policy == "tp_continuation":
                            # Allow only if last same-dir trade hit ALL TPs
                            exit_settings = last_mac.get("exit_settings")
                            if isinstance(exit_settings, str):
                                exit_settings = json.loads(exit_settings)
                            # Check targets list — all must be "filled"
                            all_tps_hit = False
                            if isinstance(exit_settings, dict):
                                targets = exit_settings.get("targets", [])
                                if not targets:
                                    # No TPs (e.g., MAC SMA-only) — treat as all hit
                                    all_tps_hit = True
                                elif isinstance(targets, list):
                                    all_tps_hit = all(
                                        t.get("status") == "filled"
                                        for t in targets
                                        if isinstance(t, dict)
                                    )
                            if not all_tps_hit:
                                mac_block_reason = "mac_same_direction_no_tp"
                        # "any_after_exit" leaves mac_block_reason as None

                        if mac_block_reason:
                            log_debug(
                                f"MAC same-dir blocked: policy={policy}, "
                                f"last_dir={last_dir}, alert_dir={alert_dir}"
                            )
                            alert_id = (
                                UUID(event.alert_id)
                                if isinstance(event.alert_id, str)
                                else event.alert_id
                            )
                            qual_id = await alert_repo.store_early_disqualification(
                                alert_id, mac_block_reason, backtest_run_uuid
                            )
                            await self._publish_disqualified(
                                event, reason=mac_block_reason, result=None
                            )
                            _record_outcome("skip", mac_block_reason)
                            return {
                                "action": "disqualified",
                                "reason": mac_block_reason,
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

                # Overnight: margin limit applies to total contracts (all directions)
                if gating_context.is_overnight:
                    total_after = gating_context.open_contracts + gating_context.position_quantity
                    if total_after > gating_context.max_open_contracts:
                        reason = (
                            f"exceeds_overnight_margin_reqts: "
                            f"{gating_context.open_contracts}+{gating_context.position_quantity}"
                            f">{gating_context.max_open_contracts}"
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
                        await self._publish_disqualified(event, reason, None)
                        _record_outcome("skip", reason)
                        return {
                            "action": "disqualified",
                            "reason": reason,
                            "qualification_tags": [],
                            "trade_alert_qualification_id": str(qual_id),
                        }

                same_dir_contracts = (
                    gating_context.open_contracts - gating_context.opposing_contracts
                )
                available_contracts = gating_context.max_open_contracts - same_dir_contracts
                if available_contracts <= 0:
                    reason = (
                        f"max_contracts_reached: "
                        f"{same_dir_contracts}/{gating_context.max_open_contracts}"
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

            # Gather levels, zones, prices, and conviction from the appropriate source
            qdata = await self._gather_qualification_data(
                event=event,
                db_pool=db_pool,
                context_ticker=context_ticker,
                oc_cfg=settings.qualification.gates.opposing_conviction,
                lc_cfg=settings.qualification.gates.level_congestion,
                position_ticker=settings.position.ticker,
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
                sibling_levels=qdata.sibling_levels,
                sibling_price=qdata.sibling_price,
                sibling_ticker=qdata.sibling_ticker,
                bb_pctb_series=qdata.bb_pctb_series,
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
        oc_cfg: OpposingConvictionGateSettings,
        lc_cfg: LevelCongestionGateSettings,
        position_ticker: str,
    ) -> QualificationData:
        """Gather levels, zones, prices, and conviction for qualification.

        Both backtest (TimeContext) and live (DB) paths produce the same
        QualificationData structure. This typed contract prevents drift —
        mypy catches missing fields if one path is updated without the other.
        """
        market_conditions: Optional[MarketConditionsDict] = None
        price_series: Optional[list[tuple[datetime, float]]] = None
        alert_time_val: Optional[datetime] = None
        sibling_levels: Optional[dict[str, LevelLookupDict]] = None
        sibling_price: Optional[float] = None

        # Resolve sibling ticker for cross-ticker LC gate
        sibling_ticker: Optional[str] = None
        if lc_cfg.enabled and lc_cfg.cross_ticker.enabled and lc_cfg.cross_ticker.ticker:
            sibling_ticker = lc_cfg.cross_ticker.ticker
            if sibling_ticker == position_ticker:
                sibling_ticker = None

        oc_sma_period = oc_cfg.sma_period
        oc_lookback = oc_cfg.lookback
        oc_normalize = oc_cfg.normalize_by_range
        oc_threshold = oc_cfg.threshold
        oc_mode = oc_cfg.mode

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

            # Fetch sibling levels for cross-ticker LC gate (backtest path)
            if sibling_ticker and alert_time_val:
                from context.time import load_time_context

                pt_tz_bt = pytz.timezone(TIMEZONE_PT)
                backtest_date = alert_time_val.astimezone(pt_tz_bt).date()
                sibling_tc = await load_time_context(
                    db_pool, backtest_date, sibling_ticker, pt_tz_bt
                )
                sibling_levels = sibling_tc.get_levels_at(alert_time_val, sibling_ticker)
                sibling_price = sibling_tc.get_price_at(alert_time_val, sibling_ticker)
                if not sibling_levels or not sibling_price:
                    sibling_levels = None
                    sibling_price = None

            cf_detail = event.time_context.get_computed_conviction_fading_detailed(
                context_ticker,
                sma_period=oc_sma_period,
                lookback=oc_lookback,
                threshold=oc_threshold,
                normalize_by_range=oc_normalize,
            )
            if cf_detail is not None and (
                cf_detail.bull_fading is not None or cf_detail.bear_fading is not None
            ):
                market_conditions = self._build_market_conditions(cf_detail, oc_threshold, oc_mode)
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

            # Fetch sibling levels for cross-ticker LC gate (live path)
            if sibling_ticker:
                sib_levels = await level_repo.get_levels_as_dict(sibling_ticker)
                sib_price = await price_repo.get_current_price(sibling_ticker)
                if sib_levels and sib_price:
                    sibling_levels = sib_levels
                    sibling_price = sib_price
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

            from utils.indicators import (
                build_candle_open_close_from_ticks,
                build_candles_ohlc_from_ticks,
                compute_conviction_fading_detailed,
            )

            if price_series:
                if oc_normalize:
                    ohlc_candles = build_candles_ohlc_from_ticks(price_series, 5)
                    cf_candles: (
                        list[tuple[datetime, float, float]]
                        | list[tuple[datetime, float, float, float, float]]
                    ) = ohlc_candles
                else:
                    cf_candles = build_candle_open_close_from_ticks(price_series, 5)
                if cf_candles:
                    cf_results = compute_conviction_fading_detailed(
                        cf_candles,
                        sma_period=oc_sma_period,
                        lookback=oc_lookback,
                        threshold=oc_threshold,
                        normalize_by_range=oc_normalize,
                    )
                    if cf_results:
                        cf_detail = cf_results[-1]
                        market_conditions = self._build_market_conditions(
                            cf_detail, oc_threshold, oc_mode
                        )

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
            market_conditions=market_conditions,
            sibling_levels=sibling_levels,
            sibling_price=sibling_price,
            sibling_ticker=sibling_ticker,
            bb_pctb_series=bb_pctb_series,
        )

    @staticmethod
    def _build_market_conditions(
        cf_detail: ConvictionFadingDetail,
        oc_threshold: float,
        oc_mode: str,
    ) -> MarketConditionsDict:
        """Build market conditions dict from conviction fading detail."""
        mc = cast(MarketConditionsDict, {})
        mc["bull_conviction_fading"] = cf_detail.bull_fading
        mc["bear_conviction_fading"] = cf_detail.bear_fading
        mc["bull_conviction_avg"] = cf_detail.bull_avg
        mc["bear_conviction_avg"] = cf_detail.bear_avg
        mc["opposing_conviction_details"] = {
            "bull_fading": cf_detail.bull_fading,
            "bear_fading": cf_detail.bear_fading,
            "bull_ratio": round(cf_detail.bull_ratio, 2)
            if cf_detail.bull_ratio is not None
            else None,
            "bear_ratio": round(cf_detail.bear_ratio, 2)
            if cf_detail.bear_ratio is not None
            else None,
            "threshold": oc_threshold,
            "candle_time": cf_detail.bar_time.isoformat(),
            "mode": oc_mode,
            "bull_avg": round(cf_detail.bull_avg, 4) if cf_detail.bull_avg is not None else None,
            "bear_avg": round(cf_detail.bear_avg, 4) if cf_detail.bear_avg is not None else None,
        }
        return mc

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
            open_contracts = sum(
                t.get("initial_quantity", t.get("quantity", 1)) for t in open_trades
            )

            # Count contracts opposing the alert direction that will actually be
            # freed by direction_change before the new trade opens.
            if event.direction and open_trades:
                from repositories.trades import _normalize_direction

                alert_trade_dir = _normalize_direction(event.direction)
                opposing_contracts = sum(
                    t.get("initial_quantity", t.get("quantity", 1))
                    for t in open_trades
                    if t.get("direction") != alert_trade_dir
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
            allowed_windows=allowed_windows_minutes,
        )


class TradeOpeningSubscriber:
    """
    Thin dispatcher: opens trades from qualified alerts.

    Subscribes to: TradeAlertQualifiedEvent

    All trade gating logic (market hours, max trades, MAC price check, etc.)
    has been consolidated into the qualification pipeline (Stages 8-12).
    This subscriber simply dispatches based on the qualification action.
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

        # Defense-in-depth: qualifier should have short-circuited TTS-only sources.
        if event.source in TTS_ONLY_SOURCES:
            log_warning(
                f"TradeOpeningSubscriber received TTS-only source {event.source}; refusing to open."
            )
            return {"action": "skip", "reason": "tts_only", "trade": None}

        # SPX 0DTE alerts: qualified but no auto-trade (manual execution)
        if event.source in _SPX_0DTE_SOURCES:
            return {"action": "spx_0dte_manual", "trade": None}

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

        # =======================================================================
        # REV EXIT: close opposing trades (body ratio gated)
        # REV-family alerts always attempt to close opposing trades. Whether
        # they also open a trade depends on qualification action below.
        # =======================================================================
        from constants.market import POWER_FAMILY, REV_FAMILY, is_bbrev_source

        if event.source in REV_FAMILY:
            if _rev_candle_passes_body_gate(event.message):
                # Check if FVGREV trades should be excluded from REV DC exits
                rev_dc_includes_fvgrev = True
                profile_config_svc = self.get_profile_config_service()
                if profile_config_svc:
                    try:
                        rev_exit_settings = await profile_config_svc.get_profile_settings()
                        if rev_exit_settings:
                            from schemas.trading_profiles import FVGREVAlertTypeConfig

                            fvgrev_cfg = rev_exit_settings.qualification.alert_types.fvgrev
                            if isinstance(fvgrev_cfg, FVGREVAlertTypeConfig):
                                rev_dc_includes_fvgrev = fvgrev_cfg.rev_dc_exit_enabled
                    except Exception:  # noqa: BLE001
                        log_warning("Failed to load FVGREV config for REV DC exit")

                closed_count = await trading_engine.close_opposing_for_rev_exit(
                    ticker=ticker,
                    direction=event.direction,
                    source=event.source,
                    time_context=effective_time_context,
                    backtest_run_id=effective_backtest_run_id,
                    include_fvgrev=rev_dc_includes_fvgrev,
                    closed_by_ref=f"alert:{alert_id}",
                )
                if closed_count > 0:
                    log_info(
                        f"REV exit: closed {closed_count} opposing trade(s) "
                        f"for {event.source} {event.direction}"
                    )
            else:
                log_debug(f"REV exit blocked by body ratio gate: {event.source} {event.direction}")

            qd = event.qualification_details or {}
            if qd.get("action", "trade") == "exit_only":
                skip_reason = str(qd.get("skip_reason", "rev_exit_only"))
                await self._set_skip_reason(alert_id, skip_reason, effective_backtest_run_id)
                return {
                    "action": "close_only",
                    "reason": skip_reason,
                    "trade": None,
                }

        # POWER EXIT: close opposing POWER_FAMILY trades (body-gated).
        # Closes opposing FVGREV only when fvgrev.power_dc_exit_enabled is set.
        if event.source in POWER_FAMILY:
            if _power_candle_passes_body_gate(event.message):
                power_dc_includes_fvgrev = False
                profile_config_svc = self.get_profile_config_service()
                if profile_config_svc:
                    try:
                        power_exit_settings = await profile_config_svc.get_profile_settings()
                        if power_exit_settings:
                            from schemas.trading_profiles import FVGREVAlertTypeConfig

                            fvgrev_cfg = power_exit_settings.qualification.alert_types.fvgrev
                            if isinstance(fvgrev_cfg, FVGREVAlertTypeConfig):
                                power_dc_includes_fvgrev = getattr(
                                    fvgrev_cfg, "power_dc_exit_enabled", False
                                )
                    except Exception:  # noqa: BLE001
                        log_warning("Failed to load FVGREV config for POWER DC exit")

                closed_count = await trading_engine.close_opposing_for_power_exit(
                    ticker=ticker,
                    direction=event.direction,
                    source=event.source,
                    time_context=effective_time_context,
                    backtest_run_id=effective_backtest_run_id,
                    include_fvgrev=power_dc_includes_fvgrev,
                    closed_by_ref=f"alert:{alert_id}",
                )
                if closed_count > 0:
                    log_info(
                        f"POWER exit: closed {closed_count} opposing trade(s) "
                        f"for {event.source} {event.direction}"
                    )
            else:
                log_debug(
                    f"POWER exit blocked by body ratio gate: {event.source} {event.direction}"
                )

            qd = event.qualification_details or {}
            if qd.get("action", "trade") == "exit_only":
                skip_reason = str(qd.get("skip_reason", "power_exit_only"))
                await self._set_skip_reason(alert_id, skip_reason, effective_backtest_run_id)
                return {
                    "action": "close_only",
                    "reason": skip_reason,
                    "trade": None,
                }

        # =======================================================================
        # MAC EXIT: close opposing MAC trades (MAC-source only)
        # When a MAC alert fires in the opposite direction, close any open MAC
        # trades in the opposing direction. Does NOT close REV/FVGREV trades.
        # =======================================================================
        if event.source == "MAC":
            closed_count = await trading_engine.close_opposing_mac_trades(
                ticker=ticker,
                direction=event.direction,
                time_context=effective_time_context,
                backtest_run_id=effective_backtest_run_id,
                closed_by_ref=f"alert:{alert_id}",
            )
            if closed_count > 0:
                log_info(
                    f"MAC exit: closed {closed_count} opposing MAC trade(s) for {event.direction}"
                )

        # =======================================================================
        # MAC SUBORDINATION: defer to FVGREV
        # MAC will not open when any FVGREV trade is active. Backtesting shows
        # MAC trades opened alongside FVGREV underperform — when FVGREV fires
        # during ON session, the market is doing something structural and EMA
        # crosses in that context are noise.
        # =======================================================================
        if event.source == "MAC":
            profile_config_service = self.get_profile_config_service()
            if profile_config_service:
                try:
                    sub_settings = await profile_config_service.get_profile_settings()
                    if sub_settings:
                        from schemas.trading_profiles import MACAlertTypeConfig

                        mac_cfg = sub_settings.qualification.alert_types.mac
                        if (
                            isinstance(mac_cfg, MACAlertTypeConfig)
                            and mac_cfg.subordinate_to_fvgrev
                        ):
                            backtest_run_uuid = (
                                UUID(effective_backtest_run_id)
                                if isinstance(effective_backtest_run_id, str)
                                else effective_backtest_run_id
                            )
                            from repositories import Repositories

                            repos = Repositories(self.get_db_pool())
                            open_trades = await repos.trades.get_open_trades_by_ticker(
                                ticker=ticker, backtest_run_id=backtest_run_uuid
                            )
                            fvgrev_open = any(
                                t.get("alert_source") == "FVGREV" for t in open_trades
                            )
                            if fvgrev_open:
                                log_debug("MAC subordinated: FVGREV trade open, skipping MAC entry")
                                await self._set_skip_reason(
                                    alert_id,
                                    "mac_subordinated_to_fvgrev",
                                    effective_backtest_run_id,
                                )
                                return {
                                    "action": "skip",
                                    "reason": "mac_subordinated_to_fvgrev",
                                    "trade": None,
                                }
                except ProfileValidationError:
                    pass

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
                qualification_result = TradeAlertQualificationResult(
                    action=str(qd.get("action", "trade")),
                    tags=cast(list[str], qd.get("tags", [])),
                    skip_reason=cast(Optional[str], qd.get("skip_reason")),
                    nearest_support=cast(Optional[NearestLevelDict], qd.get("nearest_support")),
                    nearest_resistance=cast(
                        Optional[NearestLevelDict], qd.get("nearest_resistance")
                    ),
                )

            effective_account = account_name or ("Backtest" if is_backtest else None)
            effective_position_config = position_config
            effective_exit_settings: ExitSettings | None = None
            mac_exit_override: dict[str, object] | None = None
            if settings:
                if effective_position_config is None:
                    effective_position_config = settings.position
                if settings.management.exit_settings:
                    effective_exit_settings = settings.management.exit_settings

                # MAC trades: stop loss + SMA exit only, never key level / remainder TPs.
                # MAC trades run until loss of 1m 200 SMA or opposing MAC signal.
                if event.source == "MAC":
                    from schemas.trading_profiles import (
                        MACAlertTypeConfig,
                        MACSMAExit,
                        StopLossSettings,
                    )

                    _MAC_DEFAULT_STOP = 20.0

                    mac_cfg = settings.qualification.alert_types.mac
                    mac_es = (
                        mac_cfg.exit_settings
                        if isinstance(mac_cfg, MACAlertTypeConfig) and mac_cfg.exit_settings
                        else None
                    )

                    stop_initial = (
                        mac_es.stop_loss.initial
                        if mac_es and mac_es.stop_loss and mac_es.stop_loss.initial
                        else _MAC_DEFAULT_STOP
                    )
                    stop_tighter = (
                        mac_es.stop_loss.tighter
                        if mac_es and mac_es.stop_loss and mac_es.stop_loss.tighter
                        else None
                    )
                    effective_exit_settings = ExitSettings(
                        stop_loss=StopLossSettings(initial=stop_initial, tighter=stop_tighter),
                    )

                    sma_cfg = (
                        mac_es.sma_exit if mac_es and mac_es.sma_exit else MACSMAExit(enabled=True)
                    )
                    mac_exit_override = {
                        "targets": [],
                        "sma_exit": sma_cfg.model_dump(),
                    }

                    # MAC alert price is the MA crossover level, which can lag
                    # the current market by 30+ pts in fast moves — enter via
                    # fib retrace limit instead of chasing at market.
                    _MAC_RETRACE_THRESHOLD = 30.0
                    _MAC_RETRACE_FIB = 0.5
                    _MAC_RETRACE_EXPIRY_BARS = 6
                    if trading_engine.price_provider:
                        alert_price = float(alert_data.get("price") or 0)
                        current_price_val = await trading_engine.price_provider.get_price(
                            ticker, effective_time_context
                        )
                        if current_price_val and alert_price:
                            slippage = abs(alert_price - current_price_val)
                            if slippage > _MAC_RETRACE_THRESHOLD:
                                fib_limit = current_price_val + _MAC_RETRACE_FIB * (
                                    alert_price - current_price_val
                                )
                                fib_limit = round_price_for_ticker(fib_limit, ticker)

                                sim_now: datetime = (
                                    effective_time_context.current_time
                                    if effective_time_context
                                    and effective_time_context.current_time
                                    else datetime.now(pytz.UTC)
                                )
                                expires_at = sim_now + timedelta(
                                    minutes=_MAC_RETRACE_EXPIRY_BARS * 5
                                )

                                from domain.types import (
                                    StopLossSettingsDict,
                                    TighterStopSettingsDict,
                                )

                                mac_sl: StopLossSettingsDict = {"initial": stop_initial}
                                if stop_tighter:
                                    mac_sl["tighter"] = cast(
                                        TighterStopSettingsDict, stop_tighter.model_dump()
                                    )
                                mac_exit_dict: ExitSettingsDict = {
                                    "stop_loss": mac_sl,
                                    "targets": [],
                                    "sma_exit": sma_cfg.model_dump(),
                                }

                                log_info(
                                    f"MAC entry retrace: slippage={slippage:.1f}pts "
                                    f"> {_MAC_RETRACE_THRESHOLD}pt threshold, "
                                    f"alert=${alert_price:.2f}, market=${current_price_val:.2f}, "
                                    f"limit=${fib_limit:.2f} (50% fib), "
                                    f"expires in {_MAC_RETRACE_EXPIRY_BARS} bars"
                                )

                                pending = await trading_engine.create_pending_trade(
                                    alert_id=alert_id,
                                    alert=alert_data,
                                    limit_price=fib_limit,
                                    trade_alert_qualification_id=trade_alert_qualification_id,
                                    account_name=effective_account,
                                    time_context=effective_time_context,
                                    position_config=effective_position_config,
                                    expires_at=expires_at,
                                    backtest_run_id=effective_backtest_run_id,
                                    exit_settings_override=mac_exit_dict,
                                )
                                await self._set_skip_reason(
                                    alert_id,
                                    "pending_retrace_limit",
                                    effective_backtest_run_id,
                                )
                                return TradeOpeningHandlerResultDict(
                                    action="pending",
                                    reason="mac_entry_retrace",
                                    trade=pending,
                                )

            # FVGREV/BBREV: inject stale_trade_be via extra_exit_settings
            # Uses the same override pattern as BBREV targets/sma_exit
            if event.source == "FVGREV" and settings:
                from schemas.trading_profiles import FVGREVAlertTypeConfig

                fvgrev_cfg = settings.qualification.alert_types.fvgrev
                if isinstance(fvgrev_cfg, FVGREVAlertTypeConfig) and fvgrev_cfg.stale_trade_be:
                    stb = fvgrev_cfg.stale_trade_be
                    if stb.enabled:
                        if mac_exit_override is None:
                            mac_exit_override = {}
                        mac_exit_override["stale_trade_be"] = stb.model_dump()

            # BBREV trades: stop loss + optional tighter stop, no TPs. Exit via opposing BBREV_CROSS.
            from constants.market import is_bbrev_source

            if is_bbrev_source(event.source):
                from schemas.trading_profiles import (
                    BBREVAlertTypeConfig,
                    StopLossSettings,
                    TighterStopSettings,
                )

                bbrev_stop = 60.0
                bbrev_tighter = None
                bbrev_targets: list[dict[str, object]] = []
                bbrev_sma: dict[str, object] | None = None

                if settings:
                    bbrev_cfg = settings.qualification.alert_types.bbrev
                    if isinstance(bbrev_cfg, BBREVAlertTypeConfig):
                        bbrev_stop = bbrev_cfg.stop_initial
                        if bbrev_cfg.tighter_trigger:
                            # stop_points=0 is intentional: move stop to breakeven after trigger
                            bbrev_tighter = TighterStopSettings(
                                enabled=True,
                                stop_points=0,
                                trigger_points=bbrev_cfg.tighter_trigger,
                            )
                        if bbrev_cfg.tp_points:
                            bbrev_targets.append(
                                {
                                    "points": bbrev_cfg.tp_points,
                                    "quantity": 1,
                                    "level": "bbrev_tp",
                                    "origin": "auto",
                                    "status": "pending",
                                }
                            )
                        if bbrev_cfg.sma_exit_enabled:
                            bbrev_sma = {
                                "enabled": True,
                                "period": 200,
                                "threshold_points": 5.0,
                                "grace_minutes": 15,
                            }

                effective_exit_settings = ExitSettings(
                    stop_loss=StopLossSettings(initial=bbrev_stop, tighter=bbrev_tighter),
                )
                mac_exit_override = {
                    "targets": bbrev_targets,
                }
                if bbrev_sma:
                    mac_exit_override["sma_exit"] = bbrev_sma
                if (
                    settings
                    and isinstance(bbrev_cfg, BBREVAlertTypeConfig)
                    and bbrev_cfg.stale_trade_be
                    and bbrev_cfg.stale_trade_be.enabled
                ):
                    mac_exit_override["stale_trade_be"] = bbrev_cfg.stale_trade_be.model_dump()

            result = await trading_engine.open_trade_from_qualified_alert(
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
                extra_exit_settings=mac_exit_override,
            )

            result_action = result.get("action", "opened")
            if result_action == "opened":
                log_debug(f"Trade opened from alert {event.alert_id}: {result.get('trade_id')}")
            elif result_action in ("approval_required", "pending"):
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
