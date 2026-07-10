"""
Context Alert Service - Handles CONTEXT alerts (market data updates)

Stores market context data used for trade alert qualification:
- Levels (KDL, VPL, MA, RVW, 2DVW) → levels table
- Zones (FVGNEW, FVGFILL, SUP, RES) → zones table
- Gaps (KDL) → gaps table
- Price updates (PRICE) → in-memory only (trade monitoring)

These alerts provide the contextual data that TradeAlertQualifier uses
to adjust raw confidence scores before trade decisions.

Usage:
    from services.alerts import ContextAlertService

    service = ContextAlertService(db_pool=db_pool)
    await service.store_levels_batch(ticker, levels, source, message)
"""

from datetime import datetime
from typing import Mapping, Optional

import asyncpg
import pytz

from constants.market import TIMEZONE_PT
from domain.types import (
    ContextAlertResult,
    GapMetadataDict,
)
from events import FvgNewEvent, GapDetectedEvent, get_event_bus
from repositories.alerts import AlertRepository
from repositories.zones import ZoneRepository
from utils.logger import log_debug, log_info


class ContextAlertService:
    """
    Handles CONTEXT alerts - market data that provides context for trade decisions.

    Alert types handled:
    - KDL: Key Daily Levels (prior day OHLC, overnight H/L, etc.)
    - VPL: Volume Profile Levels (POC, VAH, VAL)
    - MA: Moving Averages (EMAs, SMAs at various timeframes)
    - RVW: Rolling VWAP (daily, weekly, monthly, quarterly, yearly)
    - 2DVW: 2-Day VWAP
    - FVGNEW: FVG new zone confirmed (single zone insert)
    - FVGFILL: FVG fill notification (zone invalidation)
    - SUP: S/R consolidation zone (support - breakout up)
    - RES: S/R consolidation zone (resistance - breakout down)
    - PRICE: Price updates (for trade monitoring, in-memory only)

    Storage tables:
    - levels: price levels (KDL, VPL, MA, RVW, 2DVW)
    - zones: FVG zones, S/R consolidation zones
    - gaps: gap metadata (from KDL)
    """

    def __init__(self, db_pool: asyncpg.Pool, timezone: str = TIMEZONE_PT):
        """
        Initialize context alert service.

        Args:
            db_pool: Database connection pool
            timezone: Timezone for timestamp handling
        """
        self.db_pool = db_pool
        self.alert_repo = AlertRepository(db_pool)
        self.zone_repo = ZoneRepository(db_pool)
        self.timezone = timezone

    async def store_level(
        self,
        ticker: str,
        name: str,
        price: float,
        source: str,
        display_name: Optional[str] = None,
        message: str = "",
    ) -> ContextAlertResult:
        """
        Store a single level (MA, RVW, DVW).

        Args:
            ticker: Ticker symbol
            name: Level name (e.g., "5m8EMA", "rvw_d")
            price: Level price
            source: Alert source (MA, RVW, DVW)
            display_name: Human-readable name (e.g., "5m 8 EMA")
            message: Original alert message

        Returns:
            Response dict with status
        """
        await self.alert_repo.store_level(ticker, name, price, source, display_name, message)
        log_debug(f"Stored {source} level: {display_name or name} = {price}")

        return {"status": "ok", "type": "level", "name": name, "price": price}

    async def store_levels_batch(
        self,
        ticker: str,
        levels: Mapping[str, object],
        source: str,
        message: str = "",
        gap_metadata: Optional[GapMetadataDict] = None,
    ) -> ContextAlertResult:
        """
        Store a batch of levels (KDL, MPL).

        Args:
            ticker: Ticker symbol
            levels: Dict of level_name -> {price, display_name} or level_name -> price
            source: Alert source (KDL, VPL)
            message: Original alert message
            gap_metadata: Optional gap info from KDL alerts

        Returns:
            Response dict with count
        """
        for name, level_data in levels.items():
            # Handle both formats: {price, display_name} dict or just price
            if isinstance(level_data, dict):
                price = level_data["price"]
                display_name = level_data.get("display_name")
            else:
                price = level_data
                display_name = None
            await self.alert_repo.store_level(ticker, name, price, source, display_name, message)

        if gap_metadata:
            distance = gap_metadata.get("distance")
            direction = gap_metadata.get("direction")
            fill_price = gap_metadata.get("fill_price")
            if distance is not None and direction is not None and fill_price is not None:
                stored = await self.alert_repo.store_gap(
                    ticker, distance, direction, fill_price, message
                )
                # Gated on `stored`: TradingView redelivers this payload, and the gap
                # should be announced once per session, not once per delivery.
                if stored:
                    await get_event_bus().publish(
                        "GapDetectedEvent",
                        GapDetectedEvent(
                            ticker=ticker,
                            distance=distance,
                            direction=direction,
                            fill_price=fill_price,
                            created_at=datetime.now(pytz.UTC),
                        ),
                    )

        log_debug(f"Stored {len(levels)} levels for {ticker}")
        return {"status": "ok", "type": "levels", "count": len(levels)}

    async def store_directional_state(
        self,
        ticker: str,
        source: str,
        direction: str,
        timeframe: Optional[str] = None,
    ) -> ContextAlertResult:
        """
        Store a directional overlay (RSIDIR, TRCDIR) for the confluence engine.

        Latest-only per (ticker, source) — the confluence engine reads the current
        bull/bear/none read and decays a stale one to neutral. Never a level.
        """
        from repositories.directional_states import DirectionalStateRepository

        await DirectionalStateRepository(self.db_pool).upsert(
            ticker=ticker, source=source, direction=direction, timeframe=timeframe
        )
        log_debug(f"Stored {source} directional state: {ticker} {direction} (tf={timeframe})")
        return {"status": "ok", "type": "directional", "source": source, "direction": direction}

    async def store_zone(
        self,
        ticker: str,
        zone_type: str,
        top_price: float,
        bottom_price: float,
        source: str,
        message: str = "",
        tvid: str | None = None,
    ) -> ContextAlertResult:
        """
        Store a single new zone (FVGNEW).

        Args:
            ticker: Ticker symbol
            zone_type: Zone type ("demand" or "supply")
            top_price: Top price of zone
            bottom_price: Bottom price of zone
            source: Alert source (FVG)
            message: Original alert message

        Returns:
            Response dict with status
        """
        zone_id = await self.alert_repo.store_zone(
            ticker,
            zone_type,
            top_price,
            bottom_price,
            source,
            message,
            tvid=tvid,
        )
        log_info(f"Zone new: {ticker} | {zone_type} {bottom_price} - {top_price}")

        # Notify zone health tracker of new zone
        if zone_id is not None:
            from services.trading._zone_health_tracker import get_zone_health_tracker

            tracker = get_zone_health_tracker(ticker)
            if tracker:
                tracker.on_new_zone(
                    zone_id, zone_type, top_price, bottom_price, datetime.now(pytz.UTC)
                )

        # FVGNEW is operator-actionable (potential reversal setup forming) so
        # we emit an event for the subscriber to do TTS + push. SUP/RES also
        # come through this path but are background context, no announce.
        if source == "FVGNEW" and zone_id is not None:
            await get_event_bus().publish(
                "FvgNewEvent",
                FvgNewEvent(
                    ticker=ticker,
                    zone_id=str(zone_id),
                    zone_type=zone_type,
                    top_price=top_price,
                    bottom_price=bottom_price,
                    timestamp=datetime.now(pytz.UTC),
                ),
            )

        return {"status": "ok", "type": "zone_new", "zone_type": zone_type}
