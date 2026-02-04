"""
Trade Alert Processing Service for Keryx

Handles trade alert processing, qualification, and trade decision logic.
Extracted from TradeManager to follow Single Responsibility Principle.

===============================================================================
INTERNAL MODULE - Access only through TradeManager
===============================================================================
DO NOT import directly from backtester or other external code.
This is enforced by import-linter. Run `lint-imports` to check.

External code should use:
- TradeManager.process_trade_alert() for alert processing
===============================================================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Optional, cast
from uuid import UUID

import asyncpg
import pytz

from context import TimeContext
from domain.types import (
    ConditionAtTimeRow,
    FVGZoneDict,
    GapRow,
    LevelLookupDict,
    MarketConditionsDict,
    ParsedTradeAlertDict,
    QualificationConfigDict,
    ZoneRow,
)

# Backward compatibility alias
TimeContext = TimeContext
from services.trading._qualification import (
    TradeAlertQualifier,
    TradeAlertQualificationResult,
)
from repositories.alerts import AlertRepository
from repositories.conditions import ConditionsRepository
from repositories.levels import LevelRepository
from repositories.trades import TradeRepository
from repositories.zones import ZoneRepository
from services.profile_config import get_profile_config_service
from utils.instruments import is_market_hours_for_ticker
from utils.logger import log_debug, log_info
from services.price_provider import PriceProvider

if TYPE_CHECKING:
    from schemas.system_config import SystemConfig


@dataclass
class TradeAlertProcessingResult:
    """Result of trade alert processing - determines what action to take."""

    action: str  # "skip", "ready_to_trade", "requires_confirmation"
    alert_id: Optional[UUID] = None
    trade_alert_qualification_id: Optional[UUID] = None
    reason: Optional[str] = None
    qualified_score: Optional[int] = None
    qualification_tags: list[str] = field(default_factory=list)
    qualification_result: Optional[TradeAlertQualificationResult] = None
    alert: Optional[ParsedTradeAlertDict] = None  # Original alert data (for confirmation flow)

    def to_dict(self) -> dict[str, object]:
        """Convert to dictionary for API response."""
        result: dict[str, object] = {"action": self.action}
        if self.alert_id:
            result["alert_id"] = str(self.alert_id)
        if self.trade_alert_qualification_id:
            result["trade_alert_qualification_id"] = str(self.trade_alert_qualification_id)
        if self.reason:
            result["reason"] = self.reason
        if self.qualified_score is not None:
            result["qualified_score"] = self.qualified_score
        if self.qualification_tags:
            result["qualification_tags"] = self.qualification_tags
        if self.qualification_result:
            result["qualification"] = self.qualification_result.to_dict()
        if self.alert:
            result["alert"] = dict(self.alert)
        return result


class TradeAlertProcessingService:
    """
    Processes trade alerts and determines whether to open trades.

    Responsibilities:
    - Store incoming trade alerts
    - Run trade alert qualification pipeline
    - Apply trading rules (market hours, max trades, etc.)
    - Return decision (skip, ready_to_trade, requires_confirmation)

    Does NOT open or manage trades - that's TradeManager/TradeExecutionService.
    """

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        system_config: "SystemConfig",
        price_provider: Optional[PriceProvider] = None,
        qualification_config: Optional[QualificationConfigDict] = None,
    ):
        """
        Initialize alert processing service.

        Args:
            db_pool: asyncpg connection pool
            system_config: Typed system configuration (timezone, market hours, accounts)
            price_provider: Provider for cached underlying prices
            qualification_config: Trade alert qualification rules (from profile)
        """
        self.db = db_pool
        self.system_config = system_config
        self.tz = pytz.timezone(system_config.timezone)

        # Initialize repositories
        self.alert_repo = AlertRepository(db_pool)
        self.trade_repo = TradeRepository(db_pool)
        self.level_repo = LevelRepository(db_pool)
        self.zone_repo = ZoneRepository(db_pool)
        self.conditions_repo = ConditionsRepository(db_pool)

        # Price provider for alert qualification
        self.price_provider = price_provider

        # Parse times from typed config
        self.market_open = self._parse_time(system_config.market_open)
        self.market_close = self._parse_time(system_config.market_close)
        self.last_entry_time = self._parse_time(system_config.last_entry_time)

        # Store qualification config for later access
        self._qualification_config: QualificationConfigDict = qualification_config or {}

        # Initialize trade alert qualifier (always enabled)
        self.qualifier = TradeAlertQualifier(self._qualification_config, self.tz)

        log_info("TradeAlertProcessingService initialized")

    def _parse_time(self, time_str: str) -> time:
        """Parse HH:MM string to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))

    def _now(self) -> datetime:
        """Get current time in configured timezone."""
        # Check for mock RTH time (for testing outside RTH hours)
        mock_time_value = self.system_config.mock_rth_start_time
        if mock_time_value is not None:
            mock_time_str = str(mock_time_value).zfill(4)
            mock_hour = int(mock_time_str[:2])
            mock_minute = int(mock_time_str[2:])
            mock_time_obj = time(mock_hour, mock_minute)

            base_date = datetime.now(self.tz).date()
            mock_dt = datetime.combine(base_date, mock_time_obj)
            mock_dt = self.tz.localize(mock_dt)

            weekday = mock_dt.weekday()
            if weekday >= 5:
                days_until_monday = (7 - weekday) % 7
                mock_dt = mock_dt + timedelta(days=days_until_monday)
            return mock_dt
        return datetime.now(self.tz)

    def _current_time(self) -> time:
        """Get current time (just time component)."""
        return self._now().time()

    def is_trading_enabled(self) -> bool:
        """Trading is always enabled (config option removed)."""
        return True

    def is_market_hours(self, check_time: Optional[time] = None) -> bool:
        """Check if within market hours."""
        current = check_time if check_time else self._current_time()
        return self.market_open <= current < self.market_close

    def is_past_last_entry(self, check_time: Optional[time] = None) -> bool:
        """Check if past last entry time (no new trades)."""
        current = check_time if check_time else self._current_time()
        return current >= self.last_entry_time

    async def process_trade_alert(
        self,
        alert: ParsedTradeAlertDict,
        time_context: TimeContext,
        require_approval: bool = False,
        existing_alert_id: Optional[str] = None,
    ) -> TradeAlertProcessingResult:
        """
        Process incoming trade alert and determine action.

        Args:
            alert: Alert data dictionary
            time_context: TimeContext for time-aware operations (required).
                          context.current_time is the authority for all
                          time-dependent operations.
            require_approval: If True, always return requires_confirmation
            existing_alert_id: If provided, use this alert ID instead of storing a new alert.
                              Used for backtesting with historical alerts already in DB.

        Returns:
            TradeAlertProcessingResult with action and metadata
        """
        # Extract timestamp from historical context if provided
        simulation_timestamp = time_context.current_time if time_context else None

        # Store the alert (or use existing ID for backtesting)
        if existing_alert_id:
            from uuid import UUID

            alert_id = (
                UUID(existing_alert_id) if isinstance(existing_alert_id, str) else existing_alert_id
            )
            is_new_alert = True  # Backtesting with existing alert - treat as new for processing
        else:
            # Cast to dict until AlertRepository is updated to accept ParsedTradeAlertDict (Phase 3)
            alert_id, is_new_alert = await self.alert_repo.store_trade_alert(
                dict(alert), self.system_config.timezone
            )

        # Skip processing for duplicate alerts (same ticker/source/price/direction within 60s)
        if not is_new_alert:
            log_debug(f"Skipping duplicate alert {alert_id}")
            return TradeAlertProcessingResult(
                action="skip",
                alert_id=alert_id,
                reason="duplicate_alert",
            )

        # NOTE: (source, ticker) validation is handled by AlertQualifierSubscriber
        # in the event-driven flow. This service is used by the legacy direct-call
        # path which will be removed when the backtester is fully event-driven.

        # Determine check time for market hours (used by both qualification and execution)
        check_time = self._get_check_time(alert, simulation_timestamp)

        # =======================================================================
        # QUALIFICATION: Always qualify trade alerts with confidence > 0
        # This creates a confidence record regardless of execution decisions
        # =======================================================================
        raw_score = alert.get("raw_score", 0) or 0
        trade_alert_qualification_id = None
        qualified_score = raw_score
        qualification_tags = []
        qualification_result = None

        if raw_score > 0:
            # Use position ticker from time_context for all qualification context
            # The alert ticker is just the trigger source; qualification uses position ticker's
            # levels, zones, conditions, and current price
            from utils.instruments import validate_position_ticker

            position_ticker = time_context.ticker
            validate_position_ticker(position_ticker)  # Ensures MES1 or MNQ1

            qualification_result = await self._qualify_alert(
                alert, raw_score, position_ticker, time_context
            )

            # Store qualification record (ALWAYS, regardless of execution decisions)
            trade_alert_qualification_id = await self.alert_repo.store_confidence(
                alert_id, raw_score, qualification_result
            )

            qualified_score = qualification_result.qualified_score
            qualification_tags = qualification_result.tags
            log_info(
                f"Alert qualification: {raw_score} → {qualified_score}, tags: {qualification_tags}"
            )

        # =======================================================================
        # EXECUTION DECISIONS: Determine whether to act on the qualified alert
        # These checks happen AFTER qualification so we always have a record
        # =======================================================================

        # Check market hours (ticker-aware: futures have extended hours)
        ticker = alert.get("ticker") or ""
        check_datetime = self._get_check_datetime(alert, simulation_timestamp)

        if not is_market_hours_for_ticker(ticker, check_datetime, self.system_config.timezone):
            skip_reason = "outside_market_hours"
            if trade_alert_qualification_id:
                await self.alert_repo.set_trade_skip_reason(alert_id, skip_reason)
            return TradeAlertProcessingResult(
                action="skip",
                alert_id=alert_id,
                trade_alert_qualification_id=trade_alert_qualification_id,
                reason=skip_reason,
                qualified_score=qualified_score,
                qualification_tags=qualification_tags,
                qualification_result=qualification_result,
            )

        # Check allowed tickers
        allowed = self.system_config.allowed_tickers
        if allowed and ticker not in allowed:
            skip_reason = f"ticker_{ticker}_not_allowed"
            if trade_alert_qualification_id:
                await self.alert_repo.set_trade_skip_reason(alert_id, skip_reason)
            return TradeAlertProcessingResult(
                action="skip",
                alert_id=alert_id,
                trade_alert_qualification_id=trade_alert_qualification_id,
                reason=skip_reason,
                qualified_score=qualified_score,
                qualification_tags=qualification_tags,
                qualification_result=qualification_result,
            )

        # Check if qualifier says skip (e.g., hard rejections)
        if qualification_result and qualification_result.action == "skip":
            log_debug(
                f"Alert skipped: {raw_score} → {qualification_result.qualified_score}, "
                f"reason: {qualification_result.skip_reason}"
            )
            return TradeAlertProcessingResult(
                action="skip",
                alert_id=alert_id,
                trade_alert_qualification_id=trade_alert_qualification_id,
                reason=qualification_result.skip_reason,
                qualification_result=qualification_result,
            )

        # Check minimum score threshold
        if raw_score > 0:
            min_score = self._qualification_config.get("min_qualified_trade_alert_score", 70)
            if qualified_score < min_score:
                skip_reason = f"score_below_minimum_{min_score}"
                log_debug(f"Alert below minimum score: {qualified_score} < {min_score}")
                if trade_alert_qualification_id:
                    await self.alert_repo.set_trade_skip_reason(alert_id, skip_reason)
                return TradeAlertProcessingResult(
                    action="skip",
                    alert_id=alert_id,
                    trade_alert_qualification_id=trade_alert_qualification_id,
                    reason=skip_reason,
                    qualified_score=qualified_score,
                    qualification_tags=qualification_tags,
                    qualification_result=qualification_result,
                )

        # Check max open trades (skip in backtest mode - backtester manages its own trade count)
        # Live mode: time_context.current_time is None, check max trades
        # Backtest mode: time_context.current_time is set, skip check
        if time_context.current_time is None:
            open_trades = await self.trade_repo.get_open_trades_by_ticker(None, True)
            # Get max_open_trades from profile settings
            profile_config_service = get_profile_config_service()
            max_trades = 1  # Default
            if profile_config_service:
                try:
                    management = await profile_config_service.get_management_settings()
                    max_trades = management.max_open_trades
                except Exception:  # noqa: BLE001 - graceful fallback to default
                    pass  # Use default if profile lookup fails
            if len(open_trades) >= max_trades:
                skip_reason = f"max_trades_{max_trades}_reached"
                if trade_alert_qualification_id:
                    await self.alert_repo.set_trade_skip_reason(alert_id, skip_reason)
                return TradeAlertProcessingResult(
                    action="skip",
                    alert_id=alert_id,
                    trade_alert_qualification_id=trade_alert_qualification_id,
                    reason=skip_reason,
                    qualified_score=qualified_score,
                    qualification_tags=qualification_tags,
                    qualification_result=qualification_result,
                )

        # Check if past last entry time
        if self.is_past_last_entry(check_time):
            return TradeAlertProcessingResult(
                action="requires_confirmation",
                alert_id=alert_id,
                trade_alert_qualification_id=trade_alert_qualification_id,
                reason="past_last_entry_time",
                qualified_score=qualified_score,
                qualification_tags=qualification_tags,
                qualification_result=qualification_result,
                alert=alert,
            )

        # If require_approval is enabled
        if require_approval:
            return TradeAlertProcessingResult(
                action="requires_confirmation",
                alert_id=alert_id,
                trade_alert_qualification_id=trade_alert_qualification_id,
                reason="require_approval_enabled",
                qualified_score=qualified_score,
                qualification_tags=qualification_tags,
                qualification_result=qualification_result,
                alert=alert,
            )

        # Ready to trade
        return TradeAlertProcessingResult(
            action="ready_to_trade",
            alert_id=alert_id,
            trade_alert_qualification_id=trade_alert_qualification_id,
            qualified_score=qualified_score,
            qualification_tags=qualification_tags,
            qualification_result=qualification_result,
            alert=alert,
        )

    def _get_check_time(
        self, alert: ParsedTradeAlertDict, simulation_timestamp: Optional[datetime] = None
    ) -> Optional[time]:
        """Extract time to use for market hours check."""
        alert_timestamp = alert.get("timestamp")
        if alert_timestamp:
            from dateutil import parser as dt_parser

            try:
                ts = dt_parser.parse(alert_timestamp)
                if ts.tzinfo is None:
                    ts = self.tz.localize(ts)
                result_time: time = ts.astimezone(self.tz).time()
                return result_time
            except Exception:  # noqa: BLE001 - fallback to None if parsing fails
                pass
        elif simulation_timestamp:
            return simulation_timestamp.time()
        return None

    def _get_check_datetime(
        self, alert: ParsedTradeAlertDict, simulation_timestamp: Optional[datetime] = None
    ) -> Optional[datetime]:
        """Extract full datetime for market hours check (includes weekday info)."""
        alert_timestamp = alert.get("timestamp")
        if alert_timestamp:
            from dateutil import parser as dt_parser

            try:
                ts = dt_parser.parse(alert_timestamp)
                if ts.tzinfo is None:
                    ts = self.tz.localize(ts)
                result_dt: datetime = ts.astimezone(self.tz)
                return result_dt
            except Exception:  # noqa: BLE001 - fallback to None if parsing fails
                pass
        elif simulation_timestamp:
            return simulation_timestamp
        return None

    async def _qualify_alert(
        self,
        alert: ParsedTradeAlertDict,
        raw_score: int,
        position_ticker: str,
        time_context: Optional[TimeContext] = None,
    ) -> TradeAlertQualificationResult:
        """Run alert through qualification pipeline.

        Args:
            alert: Trade alert dict with direction, raw_score, etc.
            raw_score: Raw confidence score from the alert
            position_ticker: The position ticker to use for all context data
                (levels, zones, conditions, current price). This is the ticker
                we're actually trading, not necessarily the alert source ticker.
            time_context: TimeContext for backtesting (provides historical data)

        Note: The alert's ticker is just the source of the trigger. All qualification
        context (levels, zones, conditions, price) comes from position_ticker.
        """
        alert_ticker = alert.get("ticker")
        if not alert_ticker:
            raise ValueError("Trade alert missing required 'ticker' field")

        # All context data comes from position_ticker, not alert ticker
        # This allows SPX alerts to be qualified against MES1 levels/conditions
        levels: dict[str, LevelLookupDict]
        market_conditions: Optional[ConditionAtTimeRow]
        fvg_zones: list[FVGZoneDict]
        if time_context:
            levels = time_context.get_levels(position_ticker)
            # Cast zones from TimeContext to FVGZoneDict - qualifier handles field differences
            fvg_zones = cast(list[FVGZoneDict], time_context.get_active_zones(position_ticker))
            # TimeContext returns dict, cast to ConditionAtTimeRow (structure matches)
            raw_conditions = time_context.get_market_conditions(position_ticker)
            market_conditions = raw_conditions  # type: ignore[assignment]  # TimeContext returns compatible dict
            # Get current price for position ticker from time context
            current_price = time_context.get_price(position_ticker)
            if current_price is None:
                # Fallback to alert price if position ticker price not available
                alert_price = alert.get("price")
                current_price = float(alert_price) if alert_price is not None else 0.0
        else:
            # Live mode - query database via repositories using position_ticker
            levels = await self.level_repo.get_levels_as_dict(position_ticker)
            zones = await self.zone_repo.get_current_zones(position_ticker)
            # Cast zone rows to FVGZoneDict - qualifier handles field name differences via .get()
            fvg_zones = cast(list[FVGZoneDict], [dict(z) for z in zones])
            market_conditions = await self.conditions_repo.get_latest(position_ticker)
            # Get current price for position ticker
            current_price = None
            if self.price_provider:
                current_price = await self.price_provider.get_price(position_ticker)
            if current_price is None:
                # Fallback to alert price if position ticker price not available
                alert_price = alert.get("price")
                current_price = float(alert_price) if alert_price is not None else 0.0

        # Parse alert timestamp if provided (for historical alerts)
        alert_time = None
        alert_timestamp = alert.get("timestamp")
        if alert_timestamp:
            from dateutil import parser as dt_parser

            try:
                alert_time = dt_parser.parse(alert_timestamp)
                if alert_time.tzinfo is None:
                    alert_time = self.tz.localize(alert_time)
                else:
                    alert_time = alert_time.astimezone(self.tz)
            except Exception:  # noqa: BLE001 - fallback to current time
                pass  # Use current time if parsing fails

        # Process through qualifier
        # Cast conditions to MarketConditionsDict - qualifier handles field differences via .get()
        conditions_dict = (
            cast(MarketConditionsDict, dict(market_conditions)) if market_conditions else None
        )
        return self.qualifier.process(
            alert={
                "direction": alert.get("direction"),
                "raw_score": raw_score,
                "price": current_price,
            },
            levels=levels,
            current_price=current_price,
            fvg_zones=fvg_zones,
            market_conditions=conditions_dict,
            level_ticker=position_ticker,
            # get_price_func not passed - qualifier doesn't use it currently
            alert_time=alert_time,
        )

    # =========================================================================
    # Alert Storage Methods (delegated to repository)
    # =========================================================================

    async def store_trade_alert(self, alert: ParsedTradeAlertDict) -> UUID:
        """Store a trade alert (returns just the ID for backwards compatibility)."""
        # Cast to dict until AlertRepository is updated to accept ParsedTradeAlertDict (Phase 3)
        alert_id, _is_new = await self.alert_repo.store_trade_alert(
            dict(alert), self.system_config.timezone
        )
        return alert_id

    async def store_level_alert(
        self,
        ticker: str,
        source: str,
        level_name: str,
        level_price: float,
        current_price: float,
        distance: float,
        proximity_type: str,
        tv_alert_message: str,
        icons: Optional[str] = None,
    ) -> UUID:
        """Store a level alert."""
        return await self.alert_repo.store_level_alert(
            ticker,
            source,
            level_name,
            level_price,
            current_price,
            distance,
            proximity_type,
            tv_alert_message,
            icons,
        )

    async def store_confidence(
        self,
        alert_id: UUID,
        raw_score: int,
        qualification_result: TradeAlertQualificationResult,
    ) -> UUID:
        """Store confidence qualification result."""
        return await self.alert_repo.store_confidence(alert_id, raw_score, qualification_result)

    async def store_level(
        self,
        ticker: str,
        name: str,
        price: float,
        source: Optional[str] = None,
        display_name: Optional[str] = None,
        tv_alert_message: Optional[str] = None,
    ) -> None:
        """Store a key level."""
        await self.alert_repo.store_level(
            ticker, name, price, source, display_name, tv_alert_message
        )

    async def store_zone(
        self,
        ticker: str,
        zone_type: str,
        top: float,
        bottom: float,
        source: Optional[str] = None,
        tv_alert_message: Optional[str] = None,
    ) -> None:
        """Store a zone (FVG, etc.)."""
        await self.alert_repo.store_zone(ticker, zone_type, top, bottom, source, tv_alert_message)

    async def check_zone_fills(self, ticker: str, price: float) -> list[ZoneRow]:
        """Check and mark zone fills."""
        return await self.alert_repo.check_zone_fills(ticker, price)

    async def store_gap(
        self,
        ticker: str,
        distance: float,
        direction: str,
        fill_price: float,
        tv_alert_message: Optional[str] = None,
    ) -> None:
        """Store a gap."""
        await self.alert_repo.store_gap(ticker, distance, direction, fill_price, tv_alert_message)

    async def check_gap_fill(self, ticker: str, price: float) -> list[GapRow]:
        """Check and mark gap fills."""
        return await self.alert_repo.check_gap_fill(ticker, price)
