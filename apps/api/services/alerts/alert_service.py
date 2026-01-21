"""
Alert Service - Public API for alert processing

Handles incoming alerts from TradingView webhooks:
- Parse alert messages
- Classify alert types (trade alerts vs level alerts)
- Store alerts and levels
- Trigger trade qualification

Usage:
    from services.alerts import AlertService

    alert_service = AlertService(repos=repos)
    result = await alert_service.process_alert(raw_message)
"""

from dataclasses import dataclass, field
from typing import Optional
from uuid import UUID

import asyncpg

from repositories import Repositories

# Import private modules
from ._parser import parse_alert, get_alert_type


@dataclass
class AlertResult:
    """Result of processing an alert."""

    alert_type: str  # "trade_alert", "level", "zone", "condition", "unknown"
    success: bool
    message: Optional[str] = None
    alert_id: Optional[UUID] = None
    data: dict = field(default_factory=dict)


class AlertService:
    """
    Processes incoming alerts from TradingView webhooks.

    Responsibilities:
    - Parse raw alert messages
    - Classify alert types
    - Store to appropriate tables (trade_alerts, levels, zones, conditions)
    - Return structured results for downstream processing

    Does NOT:
    - Open trades (that's TradeService's job)
    - Qualify alerts (that's TradeService's job)

    Design principle: Parse and store only. Let orchestrator decide what to do next.
    """

    def __init__(self, db_pool: asyncpg.Pool):
        """
        Initialize alert service.

        Args:
            db_pool: Database connection pool
        """
        self.repos = Repositories(db_pool)

    # =========================================================================
    # PUBLIC API
    # =========================================================================

    async def process_alert(self, raw_message: str) -> AlertResult:
        """
        Process an incoming alert message.

        Parses the message, determines type, and stores appropriately.

        Args:
            raw_message: Raw alert message from TradingView

        Returns:
            AlertResult with type, success status, and stored data
        """
        # Parse the alert
        parsed = parse_alert(raw_message)
        if not parsed:
            return AlertResult(
                alert_type="unknown",
                success=False,
                message="Failed to parse alert",
            )

        alert_type = get_alert_type(parsed)

        # Route to appropriate handler
        if alert_type == "trade_alert":
            return await self._store_trade_alert(parsed)
        elif alert_type == "level":
            return await self._store_level(parsed)
        elif alert_type == "zone":
            return await self._store_zone(parsed)
        elif alert_type == "condition":
            return await self._store_condition(parsed)
        else:
            return AlertResult(
                alert_type="unknown",
                success=False,
                message=f"Unknown alert type: {alert_type}",
            )

    async def get_recent_alerts(
        self,
        ticker: str = None,
        limit: int = 50,
    ) -> list:
        """
        Get recent trade alerts.

        Args:
            ticker: Filter by ticker (optional)
            limit: Max number of alerts to return

        Returns:
            List of recent trade alerts
        """
        return await self.repos.alerts.get_recent(ticker=ticker, limit=limit)

    # =========================================================================
    # PRIVATE - Storage handlers
    # =========================================================================

    async def _store_trade_alert(self, parsed: dict) -> AlertResult:
        """Store a trade alert."""
        try:
            alert_id = await self.repos.alerts.create(
                ticker=parsed["ticker"],
                source=parsed["source"],
                direction=parsed["direction"],
                price=parsed["price"],
                tv_alert_message=parsed.get("raw_message", ""),
                icons=parsed.get("icons"),
            )
            return AlertResult(
                alert_type="trade_alert",
                success=True,
                alert_id=alert_id,
                data=parsed,
            )
        except Exception as e:
            return AlertResult(
                alert_type="trade_alert",
                success=False,
                message=str(e),
            )

    async def _store_level(self, parsed: dict) -> AlertResult:
        """Store a level update."""
        try:
            await self.repos.levels.upsert(
                ticker=parsed["ticker"],
                source=parsed["source"],
                level_name=parsed["level_name"],
                price=parsed["price"],
            )
            return AlertResult(
                alert_type="level",
                success=True,
                data=parsed,
            )
        except Exception as e:
            return AlertResult(
                alert_type="level",
                success=False,
                message=str(e),
            )

    async def _store_zone(self, parsed: dict) -> AlertResult:
        """Store a zone (FVG, supply/demand)."""
        try:
            await self.repos.zones.upsert(
                ticker=parsed["ticker"],
                zone_type=parsed["zone_type"],
                top=parsed["top"],
                bottom=parsed["bottom"],
            )
            return AlertResult(
                alert_type="zone",
                success=True,
                data=parsed,
            )
        except Exception as e:
            return AlertResult(
                alert_type="zone",
                success=False,
                message=str(e),
            )

    async def _store_condition(self, parsed: dict) -> AlertResult:
        """Store a market condition update."""
        try:
            await self.repos.conditions.upsert(
                ticker=parsed["ticker"],
                condition_name=parsed["condition_name"],
                value=parsed["value"],
            )
            return AlertResult(
                alert_type="condition",
                success=True,
                data=parsed,
            )
        except Exception as e:
            return AlertResult(
                alert_type="condition",
                success=False,
                message=str(e),
            )
