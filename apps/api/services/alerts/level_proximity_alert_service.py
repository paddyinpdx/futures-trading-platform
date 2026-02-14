"""
Level Proximity Alert Service - Handles PROXIMITY alerts (unknown sources)

Stores informational proximity notifications to level_alerts table.
These are alerts from unknown or unrecognized sources that don't fit
into TRADE or CONTEXT categories.

Examples:
- "Approaching 8d EMA"
- "Golden Cross" (if not from MAC source)
- Any other informational alert

Usage:
    from services.alerts import LevelProximityAlertService

    service = LevelProximityAlertService(db_pool=db_pool)
    await service.store_proximity_alert(ticker, source, ...)
"""

from typing import Optional
from uuid import UUID

import asyncpg

from constants.market import TIMEZONE_PT
from domain.types import ProximityAlertResultDict
from repositories.alerts import AlertRepository
from utils.logger import log_debug


def _extract_level_name(message: str) -> str:
    """Extract level name from alert message for level_alerts storage."""
    msg_lower = message.lower()

    if "golden cross" in msg_lower:
        return "golden_cross"
    elif "death cross" in msg_lower:
        return "death_cross"
    elif "settlement" in msg_lower:
        return "settlement"
    elif "vwap" in msg_lower:
        if "2d vwap" in msg_lower or "2-day vwap" in msg_lower:
            return "vwap_2d"
        elif "weekly vwap" in msg_lower:
            return "vwap_weekly"
        elif "monthly vwap" in msg_lower:
            return "vwap_monthly"
        elif "quarterly vwap" in msg_lower:
            return "vwap_quarterly"
        elif "yearly vwap" in msg_lower:
            return "vwap_yearly"
        elif "alt vwap" in msg_lower or "alternate vwap" in msg_lower:
            return "vwap_alt"
        else:
            return "vwap_daily"
    elif "halfback" in msg_lower or "hb" in msg_lower:
        return "halfback"
    elif "high" in msg_lower:
        return "high"
    elif "low" in msg_lower:
        return "low"
    else:
        # Extract first significant word
        words = [
            w for w in msg_lower.split() if len(w) > 3 and w not in ["the", "and", "for", "with"]
        ]
        return words[0] if words else "unknown"


def _extract_proximity_type(message: str) -> str:
    """Extract proximity type from alert message for level_alerts storage."""
    msg_lower = message.lower()

    if "cross" in msg_lower:
        return "cross"
    elif "broke" in msg_lower or "break" in msg_lower:
        return "break"
    elif "reclaim" in msg_lower:
        return "reclaim"
    else:
        return "near"


class LevelProximityAlertService:
    """
    Handles PROXIMITY alerts - informational alerts from unknown sources.

    These alerts don't trigger trades but are stored for informational purposes.
    They represent proximity notifications like "approaching level X" or
    "crossed above Y".

    Storage: level_alerts table
    """

    def __init__(self, db_pool: asyncpg.Pool, timezone: str = TIMEZONE_PT):
        """
        Initialize level proximity alert service.

        Args:
            db_pool: Database connection pool
            timezone: Timezone for timestamp handling
        """
        self.db_pool = db_pool
        self.alert_repo = AlertRepository(db_pool)
        self.timezone = timezone

    async def store_proximity_alert(
        self,
        ticker: str,
        source: str,
        price: float,
        message: str,
        icons: str = "",
        level_name: Optional[str] = None,
        proximity_type: Optional[str] = None,
    ) -> ProximityAlertResultDict:
        """
        Store a proximity alert to level_alerts table.

        Args:
            ticker: Ticker symbol
            source: Alert source
            price: Current price
            message: Original alert message
            icons: Alert icons
            level_name: Optional level name (extracted from message if not provided)
            proximity_type: Optional proximity type (extracted from message if not provided)

        Returns:
            Response dict with alert_id
        """
        # Extract level_name and proximity_type from message if not provided
        if level_name is None:
            level_name = _extract_level_name(message)
        if proximity_type is None:
            proximity_type = _extract_proximity_type(message)

        alert_id: UUID = await self.alert_repo.store_level_alert(
            ticker=ticker,
            source=source,
            level_name=level_name,
            level_price=price,
            current_price=price,
            distance=0.0,
            proximity_type=proximity_type,
            tv_alert_message=message,
            icons=icons,
        )

        log_debug(f"Stored proximity alert: {source} {level_name} @ {price}")

        return {
            "action": "stored",
            "reason": "informational alert (level_alerts)",
            "alert_id": str(alert_id),
        }
