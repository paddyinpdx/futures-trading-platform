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
    - action="confirmation_required" → publishes TradeConfirmationRequiredEvent
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Callable, Optional, cast
from uuid import UUID

import asyncpg
import pytz

from domain.types import (
    ExitSettingsDict,
    FVGZoneDict,
    JsonValue,
    MarketConditionsDict,
    NearestLevelDict,
    ParsedTradeAlertDict,
    QualificationConfigDict,
    QualificationHandlerResultDict,
    SystemConfigDict,
    TradeOpeningHandlerResultDict,
    TradeRowWithContext,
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
from repositories.backtest_runs import BacktestRunRepository
from repositories.prices import PriceRepository
from schemas.trading_profiles import PositionSettings, ProfileSettings
from services.data_availability import ALERT_TYPE_TO_SOURCES, _build_usable_alert_pairs
from services.profile_config import ProfileValidationError
from utils.logger import log_debug, log_info, log_error, log_warning

# Reverse mapping: source code → alert type config key (e.g., "REV" → "rev", "REVM" → "rev")
_SOURCE_TO_ALERT_TYPE: dict[str, str] = {
    source: alert_type
    for alert_type, sources in ALERT_TYPE_TO_SOURCES.items()
    for source in sources
}

# =============================================================================
# Backtest config cache — avoids redundant DB queries + Pydantic validation
# per alert during a backtest run. Primed by backtest_service before replay,
# cleared in its finally block.
# =============================================================================
_backtest_config_cache: dict[str, ProfileSettings] = {}


def cache_backtest_config(run_id: str, settings: ProfileSettings) -> None:
    """Prime the config cache for a backtest run."""
    _backtest_config_cache[run_id] = settings


def get_cached_backtest_config(run_id: str) -> ProfileSettings | None:
    """Get cached config for a backtest run, or None on miss."""
    return _backtest_config_cache.get(run_id)


def clear_backtest_config_cache(run_id: str) -> None:
    """Remove cached config after a backtest run finishes."""
    _backtest_config_cache.pop(run_id, None)


# =============================================================================
# Qualification batch mode — wrappers around repositories.alerts batch functions.
# The backtester uses these to avoid importing repositories directly.
# =============================================================================


def enable_qual_batch_mode() -> None:
    """Enable qualification batch accumulation for backtest."""
    from repositories.alerts import enable_qual_batch_mode as _enable

    _enable()


def disable_qual_batch_mode() -> None:
    """Disable qualification batch accumulation."""
    from repositories.alerts import disable_qual_batch_mode as _disable

    _disable()


def get_qual_batch_size() -> int:
    """Return number of pending batched qualification records."""
    from repositories.alerts import get_qual_batch_size as _get_size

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
    ):
        self.get_db_pool = get_db_pool
        self.get_profile_config_service = get_profile_config_service

    def _create_qualifier(
        self, settings: ProfileSettings, system_config: SystemConfigDict
    ) -> TradeAlertQualifier:
        from services.trading._qualification import TradeAlertQualifier

        tz = pytz.timezone(system_config.get("timezone", "America/Los_Angeles"))
        # Build the qualifier config dict from typed settings
        # exclude alert_types (used for routing, not qualification gating)
        # Cast to QualificationConfigDict since model_dump() returns dict[str, Any]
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
        from repositories.conditions import ConditionsRepository
        from repositories.levels import LevelRepository
        from repositories.zones import ZoneRepository

        db_pool = self.get_db_pool()
        if not db_pool:
            log_error("AlertQualifierSubscriber: No database pool available")
            return {
                "action": "error",
                "reason": "no_db_pool",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        # Get settings via ProfileConfigService - single source of truth
        # Use typed ProfileSettings, not legacy dict format
        settings: Optional[ProfileSettings] = None
        effective_backtest_run_id: Optional[UUID] = (
            None  # UUID of backtest run for qualification storage
        )

        profile_config_service = self.get_profile_config_service()
        if not profile_config_service:
            log_warning("AlertQualifierSubscriber: No profile config service available")
            return {
                "action": "error",
                "reason": "no_profile_config_service",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        if event.backtest_run_id:
            # Backtest mode: try cache first, fall through to DB on miss
            effective_backtest_run_id = (
                UUID(event.backtest_run_id)
                if isinstance(event.backtest_run_id, str)
                else event.backtest_run_id
            )
            settings = get_cached_backtest_config(event.backtest_run_id)
            if settings is None:
                # Cache miss — fall back to DB fetch + Pydantic validation
                backtest_repo = BacktestRunRepository(db_pool)
                backtest_run = await backtest_repo.get_by_id(effective_backtest_run_id)
                if not backtest_run:
                    log_warning(f"Backtest run {event.backtest_run_id} not found")
                    return {
                        "action": "error",
                        "reason": "backtest_run_not_found",
                        "qualification_tags": [],
                        "trade_alert_qualification_id": None,
                    }

                config_snapshot = backtest_run.get("config_snapshot")
                if not isinstance(config_snapshot, dict):
                    log_warning(f"Backtest run {event.backtest_run_id} has no config_snapshot")
                    return {
                        "action": "error",
                        "reason": "no_config_snapshot",
                        "qualification_tags": [],
                        "trade_alert_qualification_id": None,
                    }

                try:
                    settings = profile_config_service.validate_snapshot(config_snapshot)
                except ProfileValidationError as e:
                    log_warning(f"Invalid config_snapshot for backtest: {e}")
                    return {
                        "action": "error",
                        "reason": str(e),
                        "qualification_tags": [],
                        "trade_alert_qualification_id": None,
                    }
        else:
            # Live mode: use active profile
            try:
                settings = await profile_config_service.get_profile_settings()
            except ProfileValidationError as e:
                log_warning(f"Failed to load active profile: {e}")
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

        # Create alert repository early - needed for both skip and qualification paths
        alert_repo = AlertRepository(db_pool)

        # =======================================================================
        # (SOURCE, TICKER) VALIDATION
        # Check if this alert's (source, ticker) matches the profile's configured
        # alert types. This is the SINGLE SOURCE OF TRUTH for alert eligibility -
        # both live and backtest paths go through here.
        # =======================================================================
        # Use typed settings directly - no need for additional validation
        position_ticker = settings.position.ticker
        usable_pairs = _build_usable_alert_pairs(settings, position_ticker)

        alert_pair = (event.source, event.ticker)
        log_debug(
            f"Source/ticker validation: alert={alert_pair}, usable={usable_pairs}, "
            f"alert_types={settings.qualification.alert_types}"
        )
        if alert_pair not in usable_pairs:
            reason = f"alert_ticker_mismatch: {event.source}/{event.ticker}"
            log_debug(
                f"Skipping alert {event.alert_id}: {alert_pair} "
                f"not in profile's configured pairs: {usable_pairs}"
            )
            # Store disqualification record so it appears in the UI with skip reason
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
            from repositories.trades import TradeRepository

            # Determine today_start
            tz = pytz.timezone(
                profile_config_service.system_config.get("timezone", "America/Los_Angeles")
            )
            if event.time_context and event.time_context.current_time:
                current_time = event.time_context.current_time
            else:
                current_time = datetime.now(tz)
            today_start = current_time.replace(hour=0, minute=0, second=0, microsecond=0)

            trade_repo = TradeRepository(db_pool)
            backtest_run_uuid = (
                UUID(effective_backtest_run_id)
                if isinstance(effective_backtest_run_id, str)
                else effective_backtest_run_id
            )

            # Get realized P&L with effective state
            if backtest_run_uuid is not None:
                realized_pnl = await trade_repo.get_daily_realized_pnl(
                    today_start, backtest_run_uuid
                )
            else:
                repos = Repositories(db_pool)
                realized_pnl = await repos.get_effective_daily_realized_pnl(
                    target_date=current_time.date(),
                    day_start=today_start,
                )

            # Get open trades for unrealized P&L calculation
            alert_price = event.price or 0.0
            open_trades = await trade_repo.get_open_trades_by_ticker(ticker=position_ticker)
            combined_pnl = await trade_repo.get_daily_combined_pnl(
                today_start=today_start,
                open_trades=open_trades,
                current_price=alert_price,
                ticker=position_ticker,
                realized_pnl=realized_pnl,
            )

            if combined_pnl <= -daily_loss_limit:
                reason = (
                    f"daily_loss_limit_reached: "
                    f"${abs(combined_pnl):.0f} combined loss (limit: ${daily_loss_limit:.0f})"
                )
                log_info(f"TradeAlertDisqualifiedEvent: {event.message} | {reason}", "⏭️")
                alert_id = (
                    UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
                )
                qual_id = await alert_repo.store_early_disqualification(
                    alert_id, reason, backtest_run_uuid
                )
                await self._publish_disqualified(event, reason=reason, result=None)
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
            # because context data is stored/loaded for the traded instrument (e.g. MES1),
            # not the alert source (e.g. SPX). The alert may come from SPX but we
            # evaluate proximity against MES1 levels.
            context_ticker = position_ticker

            # =======================================================================
            # SKIP QUALIFICATION FAST PATH (multi-day backtest optimization)
            # Preserves: source/ticker validation (done above), max_open_trades gating,
            #            allowed_windows gating
            # Skips: level proximity scoring, zone scoring, momentum/conditions scoring
            # =======================================================================
            if event.skip_qualification:
                # Minimal gating: check max_open_trades + allowed_windows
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
                        return {
                            "action": "disqualified",
                            "reason": reason,
                            "qualification_tags": [],
                            "trade_alert_qualification_id": str(qual_id),
                        }

                same_dir_count = (
                    gating_context.open_trade_count - gating_context.opposing_trade_count
                )
                if same_dir_count >= gating_context.max_open_trades:
                    reason = (
                        f"max_open_trades_reached: "
                        f"{same_dir_count}/{gating_context.max_open_trades}"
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
                    return {
                        "action": "disqualified",
                        "reason": reason,
                        "qualification_tags": [],
                        "trade_alert_qualification_id": str(qual_id),
                    }

                # Check REV one-per-direction in fast path
                if gating_context.has_same_direction_rev_trade and event.source in ("REV", "REVM"):
                    from repositories.trades import _normalize_direction

                    reason = (
                        f"duplicate_rev_direction:{_normalize_direction(event.direction or '')}"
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
                    return {
                        "action": "disqualified",
                        "reason": reason,
                        "qualification_tags": [],
                        "trade_alert_qualification_id": str(qual_id),
                    }

                # Check REV counter-FVGREV in fast path
                if gating_context.has_nearby_opposing_fvgrev_trade and event.source in (
                    "REV",
                    "REVM",
                ):
                    from repositories.trades import _normalize_direction

                    reason = f"rev_counter_fvgrev:{_normalize_direction(event.direction or '')}"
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
                    return {
                        "action": "disqualified",
                        "reason": reason,
                        "qualification_tags": [],
                        "trade_alert_qualification_id": str(qual_id),
                    }

                # Store minimal qualification record
                alert_id = (
                    UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
                )
                from services.trading._qualification import TradeAlertQualificationResult

                skip_result = TradeAlertQualificationResult(
                    action="trade",
                    tags=[],
                )
                qual_id = await alert_repo.store_qualification(
                    alert_id, skip_result, backtest_run_id=effective_backtest_run_id
                )
                await self._publish_qualified(event, [], skip_result, qual_id)
                return {
                    "action": "qualified",
                    "qualification_tags": [],
                    "trade_alert_qualification_id": str(qual_id) if qual_id else None,
                }

            # Get context data - use time_context if provided (backtesting)
            market_conditions: Optional[MarketConditionsDict] = None
            price_series: Optional[list[tuple[datetime, float]]] = None
            alert_time_val: Optional[datetime] = None
            if event.time_context:
                levels = event.time_context.get_levels(context_ticker)
                fvg_zones = event.time_context.get_active_zones(context_ticker)
                mc = event.time_context.get_market_conditions(context_ticker)
                market_conditions = cast(MarketConditionsDict, mc) if mc else None
                price_series = event.time_context.prices
                alert_time_val = event.time_context.current_time
            else:
                # Live mode - query database via repositories
                level_repo = LevelRepository(db_pool)
                zone_repo = ZoneRepository(db_pool)
                conditions_repo = ConditionsRepository(db_pool)
                levels = await level_repo.get_levels_as_dict(context_ticker)
                zones = await zone_repo.get_current_zones(context_ticker)
                fvg_zones = [
                    {
                        "direction": z["direction"],
                        "top": float(z["top"]),
                        "bottom": float(z["bottom"]),
                        "created_at": z.get("timestamp"),
                    }
                    for z in zones
                ]
                conditions_row = await conditions_repo.get_latest(context_ticker)
                market_conditions = (
                    cast(MarketConditionsDict, dict(conditions_row)) if conditions_row else None
                )
                # Fetch price series for level freshness scoring
                from datetime import date as date_type

                price_repo = PriceRepository(db_pool)
                today = date_type.today()
                price_rows = await price_repo.get_prices_for_date(context_ticker, today)
                price_series = [(row["timestamp"], row["price"]) for row in price_rows]
                alert_time_val = event.timestamp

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
                levels=levels,
                current_price=current_price,
                fvg_zones=cast(list[FVGZoneDict], fvg_zones),
                market_conditions=market_conditions,
                level_ticker=context_ticker,
                gating_context=gating_context,
                price_series=price_series,
                alert_time=alert_time_val,
            )

            # Store qualification record and capture the ID
            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            trade_alert_qualification_id = await alert_repo.store_qualification(
                alert_id, result, backtest_run_id=effective_backtest_run_id
            )

            qualification_tags = result.tags

            # Check qualification result action
            if result.action == "skip":
                skip_reason = result.skip_reason or "unknown"
                log_info(
                    f"TradeAlertDisqualifiedEvent: {event.message} | reason={skip_reason}", "🚫"
                )
                await self._publish_disqualified(event, skip_reason, result)
                return {
                    "action": "disqualified",
                    "reason": skip_reason,
                    "qualification_tags": qualification_tags,
                    "trade_alert_qualification_id": str(trade_alert_qualification_id)
                    if trade_alert_qualification_id
                    else None,
                }
            else:
                log_info(
                    f"TradeAlertQualifiedEvent: {event.message} | action={result.action}", "✅"
                )
                # Both "trade" and "confirmation_required" are published as qualified
                # The TradeOpeningSubscriber reads the action from qualification_details
                await self._publish_qualified(
                    event,
                    qualification_tags,
                    result,
                    trade_alert_qualification_id,
                )
                return {
                    "action": "qualified",
                    "qualification_tags": qualification_tags,
                    "trade_alert_qualification_id": str(trade_alert_qualification_id)
                    if trade_alert_qualification_id
                    else None,
                }

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error qualifying alert {event.alert_id}: {e}")

            # Publish disqualified on error
            await self._publish_disqualified(event, f"qualification_error: {e}", None)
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
                trade_opened=False,  # Not yet - TradeOpeningSubscriber handles this
                trade_id=None,
                # Propagate backtest context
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
                # Propagate backtest context
                time_context=event.time_context,
                backtest_run_id=event.backtest_run_id,
            ),
        )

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
        from repositories.trades import TradeRepository
        from services.trading._qualification import TradeGatingContext

        is_backtest = bool(event.backtest_run_id)
        timezone = system_config.get("timezone", "America/Los_Angeles")
        tz = pytz.timezone(timezone)

        # Determine current time
        if event.time_context and event.time_context.current_time:
            current_time = event.time_context.current_time
        else:
            current_time = datetime.now(tz)

        # Fetch open trade count and compute opposing trades
        # Backtest: only this run's trades. Live: Effective State (latest backtest + live).
        open_trade_count = 0
        opposing_trade_count = 0
        has_same_direction_rev_trade = False
        has_nearby_opposing_fvgrev_trade = False
        if db_pool:
            from repositories.trades import OPEN_STATUSES

            trade_repo = TradeRepository(db_pool)
            if is_backtest and event.backtest_run_id:
                open_trades = await trade_repo.get_trades_by_run(
                    OPEN_STATUSES, UUID(event.backtest_run_id)
                )
            else:
                from repositories.backtest_runs import BacktestRunRepository

                bt_repo = BacktestRunRepository(db_pool)
                target_date = current_time.date()
                latest_run = await bt_repo.get_latest_for_date(target_date)
                if not latest_run:
                    latest_run = await bt_repo.get_latest_completed_before(target_date)

                backtest_trades: list[TradeRowWithContext] = []
                if latest_run:
                    backtest_trades = await trade_repo.get_trades_by_run(
                        OPEN_STATUSES, latest_run["id"]
                    )
                live_trades = await trade_repo.get_non_backtest_trades(OPEN_STATUSES)
                open_trades = backtest_trades + live_trades
            open_trade_count = len(open_trades)

            # Count trades opposing the alert direction (they'll be closed by
            # direction_change logic before the new trade opens)
            if event.direction and open_trades:
                from repositories.trades import _normalize_direction

                alert_trade_dir = _normalize_direction(event.direction)
                opposing_trade_count = sum(
                    1 for t in open_trades if t.get("direction") != alert_trade_dir
                )

            # Check for same-direction REV trades (for duplicate_rev_direction gate)
            rev_gate = settings.qualification.gates.duplicate_rev_direction
            if (
                rev_gate.enabled
                and event.source in ("REV", "REVM")
                and event.direction
                and open_trades
            ):
                from repositories.trades import _normalize_direction

                alert_trade_dir = _normalize_direction(event.direction)
                has_same_direction_rev_trade = any(
                    t.get("alert_source") in ("REV", "REVM")
                    and t.get("direction") == alert_trade_dir
                    for t in open_trades
                )

            # Check for nearby opposing FVGREV trades (for rev_counter_fvgrev gate)
            rcf_gate = settings.qualification.gates.rev_counter_fvgrev
            if (
                rcf_gate.enabled
                and event.source in ("REV", "REVM")
                and event.direction
                and event.price
                and open_trades
            ):
                from repositories.trades import _normalize_direction

                alert_trade_dir = _normalize_direction(event.direction)
                alert_price = float(event.price)
                max_dist = rcf_gate.max_distance
                has_nearby_opposing_fvgrev_trade = any(
                    t.get("alert_source") == "FVGREV"
                    and t.get("direction") != alert_trade_dir
                    and abs(float(t.get("entry_price", 0)) - alert_price) <= max_dist
                    for t in open_trades
                )

        # Fetch require_approval (skip for backtest)
        require_approval = False
        if not is_backtest and db_pool:
            from repositories.system_settings import SystemSettingsRepository

            settings_repo = SystemSettingsRepository(db_pool)
            require_approval = await settings_repo.get_bool(
                "require_approval_always", default=False
            )

        # Get current market price for MAC check
        current_market_price: Optional[float] = None
        if event.time_context:
            current_market_price = event.time_context.get_price(ticker)
        elif db_pool:
            price_repo = PriceRepository(db_pool)
            current_market_price = await price_repo.get_ticker_price(ticker)

        # Last entry time: skip for backtest (None = no check)
        last_entry_time: Optional[str] = None
        if not is_backtest:
            last_entry_time = settings.management.last_entry_time

        # Per-source allowed trading windows
        allowed_windows_minutes: list[tuple[int, int]] = []
        alert_type_key = _SOURCE_TO_ALERT_TYPE.get(event.source)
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

        return TradeGatingContext(
            current_time=current_time,
            open_trade_count=open_trade_count,
            max_open_trades=settings.management.max_open_trades,
            require_approval=require_approval,
            last_entry_time=last_entry_time,
            allowed_tickers=system_config.get("allowed_tickers", []),
            system_timezone=timezone,
            current_market_price=current_market_price,
            opposing_trade_count=opposing_trade_count,
            has_same_direction_rev_trade=has_same_direction_rev_trade,
            has_nearby_opposing_fvgrev_trade=has_nearby_opposing_fvgrev_trade,
            allow_opening_trades_during_extended_hours=settings.management.allow_opening_trades_during_extended_hours,
            allowed_windows=allowed_windows_minutes,
        )


class TradeOpeningSubscriber:
    """
    Thin dispatcher: opens trades from qualified alerts.

    Subscribes to: TradeAlertQualifiedEvent
    Publishes: TradeConfirmationRequiredEvent (when action=confirmation_required)

    All trade gating logic (market hours, max trades, MAC price check, etc.)
    has been consolidated into the qualification pipeline (Stages 8-13).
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
        Dispatch a qualified alert to the appropriate action.

        Reads the action from qualification_details:
        - "trade" → open trade via trading engine
        - "confirmation_required" → publish TradeConfirmationRequiredEvent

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
        from events import TradeConfirmationRequiredEvent

        # Read action from qualification pipeline result
        qualification_action = "trade"  # default for backward compatibility
        if event.qualification_details:
            qualification_action = str(event.qualification_details.get("action", "trade"))

        ticker = event.ticker
        alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id

        # Prefer event's backtest context, fall back to parameters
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

        # Handle confirmation_required: publish event and return
        if qualification_action == "confirmation_required":
            skip_reason = str(
                event.qualification_details.get("skip_reason", "requires_confirmation")
                if event.qualification_details
                else "requires_confirmation"
            )
            log_info(f"TradeConfirmationRequiredEvent: {event.message} | {skip_reason}", "⏳")
            await get_event_bus().publish(
                "TradeConfirmationRequiredEvent",
                TradeConfirmationRequiredEvent(
                    alert_id=str(alert_id),
                    alert={
                        "ticker": ticker,
                        "source": event.source,
                        "message": event.message,
                        "direction": event.direction,
                        "price": event.price,
                        "icons": event.icons,
                    },
                    qualification_tags=event.qualification_tags or [],
                    reason=skip_reason,
                    timestamp=datetime.now(pytz.UTC),
                ),
            )
            return {
                "action": "confirmation_required",
                "reason": skip_reason,
                "trade": None,
            }

        # action="trade" — open the trade
        try:
            # Load settings for backtest config (position, exit settings)
            settings: Optional[ProfileSettings] = None
            if is_backtest:
                # Try cache first (primed by backtest_service)
                if effective_backtest_run_id:
                    run_id_str = (
                        str(effective_backtest_run_id)
                        if not isinstance(effective_backtest_run_id, str)
                        else effective_backtest_run_id
                    )
                    settings = get_cached_backtest_config(run_id_str)
                # Cache miss — fall back to DB
                if settings is None:
                    profile_config_service = self.get_profile_config_service()
                    if profile_config_service:
                        db_pool = self.get_db_pool()
                        backtest_repo = BacktestRunRepository(db_pool)
                        run_id = (
                            UUID(effective_backtest_run_id)
                            if isinstance(effective_backtest_run_id, str)
                            else effective_backtest_run_id
                        )
                        backtest_run = await backtest_repo.get_by_id(run_id) if run_id else None
                        snapshot = backtest_run.get("config_snapshot") if backtest_run else None
                        if isinstance(snapshot, dict):
                            try:
                                settings = profile_config_service.validate_snapshot(snapshot)
                            except ProfileValidationError as e:
                                log_warning(f"Invalid config_snapshot for backtest: {e}")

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

            # Reconstruct qualification_result from event.qualification_details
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
            effective_exit_settings: ExitSettingsDict | None = None
            effective_retrace_pct: float | None = None
            effective_min_body_pts: float | None = None
            if is_backtest and settings:
                if effective_position_config is None:
                    effective_position_config = settings.position
                if settings.management.exit_settings:
                    effective_exit_settings = cast(
                        ExitSettingsDict,
                        settings.management.exit_settings.model_dump(),
                    )
                # Pass entry settings for retrace-based entries
                entry_settings = settings.management.entry_settings
                effective_retrace_pct = entry_settings.retrace_pct
                effective_min_body_pts = entry_settings.min_body_pts
            elif not is_backtest:
                # Live mode: resolve entry settings from active profile
                profile_svc = self.get_profile_config_service()
                if profile_svc:
                    try:
                        live_settings = await profile_svc.get_management_settings()
                        live_entry = live_settings.entry_settings
                        effective_retrace_pct = live_entry.retrace_pct
                        effective_min_body_pts = live_entry.min_body_pts
                    except Exception:  # noqa: BLE001 - non-critical, defaults apply
                        pass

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
                retrace_pct=effective_retrace_pct,
                min_body_pts=effective_min_body_pts,
            )

            result_action = result.get("action", "opened")
            if result_action == "opened":
                log_debug(f"Trade opened from alert {event.alert_id}: {result.get('trade_id')}")
            elif result_action in ("approval_required", "pending"):
                log_debug(
                    f"Pending order created from alert {event.alert_id}: {result.get('trade_id')}"
                )
            else:
                log_debug(f"Trade not opened for alert {event.alert_id}: {result.get('reason')}")
                reason = result.get("reason") or result_action
                await self._set_skip_reason(
                    alert_id, f"trade_open_failed: {reason}", effective_backtest_run_id
                )

            return {
                "action": result_action,
                "reason": result.get("reason"),
                "trade": result.get("trade"),
            }

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error opening trade from alert {event.alert_id}: {e}")
            await self._set_skip_reason(
                alert_id, f"trade_open_error: {e}", effective_backtest_run_id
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
) -> None:
    # Alert qualifier - qualifies stored alerts
    qualifier = AlertQualifierSubscriber(
        get_db_pool=get_db_pool,
        get_profile_config_service=get_profile_config_service,
    )
    event_bus.subscribe("TradeAlertStoredEvent", qualifier.handle)

    # Trade opener - opens trades from qualified alerts
    if get_trading_engine is not None:
        opener = TradeOpeningSubscriber(
            get_trading_engine=get_trading_engine,
            get_profile_config_service=get_profile_config_service,
            get_db_pool=get_db_pool,
        )
        event_bus.subscribe("TradeAlertQualifiedEvent", opener.handle)

    log_info("Alert subscribers registered")
