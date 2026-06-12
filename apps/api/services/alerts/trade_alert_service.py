"""
Trade Alert Service - Handles TRADE alerts (FVGREV, BBREV, NWC, etc.)

Stores actionable trade alerts to trade_alerts table and publishes events
for downstream processing (qualification, trade opening).

Event-Driven Flow:
    1. Handler calls TradeAlertService.store_trade_alert()
    2. TradeAlertService stores alert → publishes TradeAlertStoredEvent
    3. AlertQualifierSubscriber qualifies → publishes TradeAlertQualifiedEvent
    4. TradeOpeningSubscriber → calls TradeManagementService.open_trade()

Usage:
    from services.alerts import TradeAlertService

    alert_service = TradeAlertService(db_pool=db_pool)
    alert_id = await alert_service.store_trade_alert(alert_data)
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Optional, cast
from uuid import UUID

from domain.types import ParsedTradeAlertDict, TradeAlertForBacktest, TradeAlertMetadataDict

import asyncpg
import pytz

from constants.market import TIMEZONE_PT

if TYPE_CHECKING:
    from context.time import TimeContext

from domain.types import JsonValue, TradeAlertWithQualification
from events import TradeAlertStoredEvent, get_event_bus
from repositories import Repositories
from schemas.alerts import TradeAlertRequest
from utils.logger import log_debug
from utils.transformers import safe_jsonb


@dataclass
class AlertResult:
    """Result of processing an alert."""

    alert_type: str  # "trade_alert", "level", "zone", "condition", "unknown"
    success: bool
    message: Optional[str] = None
    alert_id: Optional[UUID] = None
    data: dict[str, JsonValue] = field(default_factory=dict)


class TradeAlertService:
    """
    Handles TRADE alerts (FVGREV, BBREV, NWC).

    Stores actionable trade alerts to trade_alerts table and publishes
    TradeAlertStoredEvent for downstream processing.

    Does NOT:
    - Qualify alerts (AlertQualifierSubscriber does this)
    - Open trades (TradeOpeningSubscriber does this)
    - Handle CONTEXT alerts (ContextAlertService does this)
    - Handle PROXIMITY alerts (LevelProximityAlertService does this)

    Design principle: Parse, store, publish event. Subscribers handle the rest.
    """

    def __init__(self, db_pool: asyncpg.Pool, timezone: str = TIMEZONE_PT):
        """
        Initialize trade alert service.

        Args:
            db_pool: Database connection pool
            timezone: Timezone for timestamp handling
        """
        self.db_pool = db_pool
        self.repos = Repositories(db_pool)
        self.timezone = timezone

    # =========================================================================
    # PUBLIC API
    # =========================================================================

    async def store_trade_alert(
        self,
        alert: TradeAlertRequest,
        publish_event: bool = True,
        time_context: Optional["TimeContext"] = None,
        backtest_run_id: Optional[str] = None,
    ) -> tuple[UUID, bool]:
        """
        Store a trade alert and optionally publish TradeAlertStoredEvent.

        This is the entry point for the event-driven alert flow:
        1. Store alert to database
        2. Publish TradeAlertStoredEvent
        3. AlertQualifierSubscriber handles qualification
        4. TradeOpeningSubscriber handles trade decision

        Args:
            alert: TradeAlertRequest with ticker, source, direction, price, message, icons
            publish_event: Whether to publish TradeAlertStoredEvent (default True)
            time_context: Optional TimeContext for backtesting

        Returns:
            Tuple of (alert_id, is_new_alert)
        """
        alert_dict = cast(
            ParsedTradeAlertDict,
            {
                "ticker": alert.ticker,
                "source": alert.source,
                "direction": alert.direction,
                "price": alert.price,
                "message": alert.message,
                "icons": alert.icons,
                "timestamp": alert.timestamp,
                "metadata": alert.metadata,
                "alert_tvid": alert.alert_tvid,
                "zone_tvid": alert.zone_tvid,
            },
        )

        # Store to database
        alert_id, is_new = await self.repos.alerts.store_trade_alert(alert_dict, self.timezone)

        if not is_new:
            log_debug(f"Duplicate alert, skipping event: {alert_id}")
            return alert_id, False

        if publish_event:
            event = TradeAlertStoredEvent(
                alert_id=str(alert_id),
                ticker=alert.ticker,
                source=alert.source,
                message=alert.message,
                direction=alert.direction,
                price=alert.price,
                icons=alert.icons,
                timestamp=datetime.now(pytz.UTC),
                time_context=time_context,
                backtest_run_id=backtest_run_id,
                metadata=cast(TradeAlertMetadataDict, alert.metadata) if alert.metadata else None,
            )
            await get_event_bus().publish("TradeAlertStoredEvent", event)
            log_debug(f"Published TradeAlertStoredEvent for alert {alert_id}")

        return alert_id, True

    async def publish_historical_alert(
        self,
        alert_id: UUID,
        time_context: "TimeContext",
        backtest_run_id: str,
        skip_qualification: bool = False,
        alert_data: Optional[TradeAlertForBacktest | dict[str, object]] = None,
    ) -> bool:
        """
        Publish TradeAlertStoredEvent for an existing historical alert.

        Used by the backtester to replay alerts through the event system.
        The alert already exists in the database - we publish the event
        with backtest context so subscribers process it identically to live alerts.

        Args:
            alert_id: UUID of the existing alert
            time_context: TimeContext for historical data lookups
            backtest_run_id: ID of the backtest run (used for profile lookup)
            skip_qualification: Skip full qualification pipeline (fast path)
            alert_data: Pre-loaded alert dict (avoids DB fetch when backtester
                        already has the data from get_trade_alerts_for_backtest)

        Returns:
            True if event was published, False if alert not found
        """
        alert: TradeAlertForBacktest | dict[str, object]
        if alert_data is not None:
            alert = alert_data
        else:
            fetched = await self.repos.alerts.get_alert_by_id(alert_id)
            if not fetched:
                log_debug(f"Alert {alert_id} not found, cannot publish historical event")
                return False
            alert = fetched

        message = str(alert.get("tv_alert_message", ""))
        source = str(alert.get("source", ""))

        # Backtest replay loads metadata straight from JSONB, which asyncpg
        # surfaces as a JSON string. safe_jsonb decodes it so the event carries a
        # dict like the live path — otherwise dict-keyed reads (confirmed-reversal
        # discriminator) fail and HTF reversals never open trades in backtests.
        raw_md = safe_jsonb(alert.get("metadata"))

        event = TradeAlertStoredEvent(
            alert_id=str(alert_id),
            ticker=str(alert.get("ticker", "")),
            source=source,
            message=message,
            # Live path stuffs `direction` in the parsed-alert dict; backtest
            # replay loads straight from the DB which surfaces `bias`. Read
            # both at the event-publish boundary.
            direction=alert.get("bias") or alert.get("direction"),  # type: ignore[arg-type]
            price=float(str(alert["price"])) if alert.get("price") else None,
            icons=str(alert.get("icons", "")),
            timestamp=alert.get("created_at") or alert.get("timestamp") or datetime.now(pytz.UTC),  # type: ignore[arg-type]  # datetime from DB row
            time_context=time_context,
            backtest_run_id=backtest_run_id,
            skip_qualification=skip_qualification,
            metadata=cast(Optional[TradeAlertMetadataDict], raw_md),
        )
        await get_event_bus().publish("TradeAlertStoredEvent", event)
        log_debug(f"Published historical TradeAlertStoredEvent for alert {alert_id}")
        return True

    async def get_recent_alerts(
        self,
        ticker: Optional[str] = None,
        limit: int = 50,
    ) -> list[TradeAlertWithQualification]:
        """
        Get recent trade alerts.

        Args:
            ticker: Filter by ticker (optional)
            limit: Max number of alerts to return

        Returns:
            List of recent trade alerts
        """
        # Use get_trade_alerts with today's date to get recent alerts
        # Note: ticker filtering is not directly supported by get_trade_alerts
        # TODO: Add ticker filtering to get_trade_alerts if needed
        return await self.repos.alerts.get_trade_alerts(limit=limit)
