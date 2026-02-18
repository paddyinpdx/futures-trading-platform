"""
Context Alert Service - Handles CONTEXT alerts (market data updates)

Stores market context data used for trade alert qualification:
- Levels (KDL, MPL, MA, RVW, DVW) → levels table
- Zones (FVGNEW, FVGFILL, SUP, RES) → zones table
- Conditions (COND) → conditions table
- Gaps (KDL) → gaps table
- Price updates (PRICE) → in-memory only (trade monitoring)

These alerts provide the contextual data that TradeAlertQualifier uses
to adjust raw confidence scores before trade decisions.

Usage:
    from services.alerts import ContextAlertService

    service = ContextAlertService(db_pool=db_pool)
    await service.store_levels_batch(ticker, levels, source, message)
"""

import asyncio
from datetime import datetime
from typing import Mapping, Optional

import asyncpg
import pytz

from constants.market import TIMEZONE_PT
from domain.types import (
    ConditionsInputDict,
    ContextAlertResult,
    GapMetadataDict,
    JsonValue,
)
from events import MarketConditionsChangedEvent, get_event_bus
from repositories.alerts import AlertRepository
from repositories.conditions import ConditionsRepository
from repositories.zones import ZoneRepository
from services.broadcaster import send_to_frontend
from utils.logger import log_debug, log_error, log_info


class ContextAlertService:
    """
    Handles CONTEXT alerts - market data that provides context for trade decisions.

    Alert types handled:
    - KDL: Key Daily Levels (prior day OHLC, overnight H/L, etc.)
    - MPL: Market Profile Levels (VAH, VAL, POC, etc.)
    - MA: Moving Averages (EMAs, SMAs at various timeframes)
    - RVW: Rolling VWAP (daily, weekly, monthly, quarterly, yearly)
    - DVW: Daily VWAP (1-3 day anchored VWAPs)
    - FVGNEW: FVG new zone confirmed (single zone insert)
    - FVGFILL: FVG fill notification (zone invalidation)
    - SUP: S/R consolidation zone (support - breakout up)
    - RES: S/R consolidation zone (resistance - breakout down)
    - COND: Market conditions (opinion score, momentum, volatility)
    - PRICE: Price updates (for trade monitoring, in-memory only)

    Storage tables:
    - levels: price levels (KDL, MPL, MA, RVW, DVW)
    - zones: FVG zones, S/R consolidation zones
    - conditions: market conditions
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
        self.conditions_repo = ConditionsRepository(db_pool)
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
            source: Alert source (KDL, MPL)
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

        # Store gap metadata if present (from KDL alerts)
        if gap_metadata:
            distance = gap_metadata.get("distance")
            direction = gap_metadata.get("direction")
            fill_price = gap_metadata.get("fill_price")
            if distance is not None and direction is not None and fill_price is not None:
                await self.alert_repo.store_gap(ticker, distance, direction, fill_price, message)
                # Broadcast gap update to WebSocket clients
                gap_message: dict[str, JsonValue] = {
                    "ticker": ticker,
                    "distance": distance,
                    "direction": direction,
                    "fill_price": fill_price,
                    "created_at": datetime.now(pytz.UTC).isoformat(),
                }
                asyncio.create_task(send_to_frontend("GapDetectedEvent", gap_message))

        log_debug(f"Stored {len(levels)} levels for {ticker}")
        return {"status": "ok", "type": "levels", "count": len(levels)}

    async def store_zone(
        self,
        ticker: str,
        zone_type: str,
        top_price: float,
        bottom_price: float,
        source: str,
        message: str = "",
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
        await self.alert_repo.store_zone(
            ticker,
            zone_type,
            top_price,
            bottom_price,
            source,
            message,
        )
        log_info(f"Zone new: {ticker} | {zone_type} {bottom_price} - {top_price}")
        return {"status": "ok", "type": "zone_new", "zone_type": zone_type}

    async def invalidate_zone(
        self,
        ticker: str,
        zone_type: str,
        top_price: float,
        bottom_price: float,
    ) -> ContextAlertResult:
        """
        Invalidate a zone (FVGFILL).

        Args:
            ticker: Ticker symbol
            zone_type: Zone type (e.g., "demand", "supply")
            top_price: Top of zone
            bottom_price: Bottom of zone

        Returns:
            Response dict with status
        """
        await self.zone_repo.invalidate_zone_by_details(
            ticker, str(zone_type), float(top_price), float(bottom_price)
        )
        log_info(f"Zone filled: {ticker} | {zone_type} {bottom_price} - {top_price}")
        return {"status": "ok", "type": "zone_fill", "zone_type": zone_type}

    async def store_market_conditions(
        self,
        ticker: str,
        conditions: ConditionsInputDict,
        source: str,
        message: str = "",
    ) -> ContextAlertResult:
        """
        Store market conditions (COND).

        Args:
            ticker: Ticker symbol
            conditions: Conditions dict with opinion_score, momentum_state, etc.
            source: Alert source (COND)
            message: Original alert message

        Returns:
            Response dict with status
        """
        try:
            await self.conditions_repo.insert(
                ticker=ticker,
                opinion_score=conditions["opinion_score"],
                overextension=conditions["overextension"],
                momentum_state=conditions["momentum_state"],
                volatility_percentile=conditions["volatility_percentile"],
                price_deviation=conditions["price_deviation"],
                source=source,
                tv_alert_message=message,
                volume_surge=conditions.get("volume_surge"),
                price_structure=conditions.get("price_structure"),
                time_multiplier=conditions.get("time_multiplier"),
                session_progress=conditions.get("session_progress"),
                adx=conditions.get("adx"),
                adx_exhausted=conditions.get("adx_exhausted"),
                choppiness=conditions.get("choppiness"),
                bull_conviction_fading=conditions.get("bull_conviction_fading"),
                bear_conviction_fading=conditions.get("bear_conviction_fading"),
            )

            log_debug(
                f"Conditions Received: {ticker} | Opinion: {conditions['opinion_score']} | "
                f"Mom: {conditions['momentum_state']} | Vol: {conditions['volatility_percentile']}%ile",
                "📊",
            )

            # Publish market conditions event (triggers WebSocket broadcast)
            conditions_data: dict[str, JsonValue] = {
                "ticker": ticker,
                "opinion_score": conditions["opinion_score"],
                "overextension": conditions["overextension"],
                "momentum_state": conditions["momentum_state"],
                "volatility_percentile": conditions["volatility_percentile"],
                "price_deviation": conditions["price_deviation"],
                "volume_surge": conditions.get("volume_surge"),
                "price_structure": conditions.get("price_structure"),
                "time_multiplier": conditions.get("time_multiplier"),
                "session_progress": conditions.get("session_progress"),
                "adx": conditions.get("adx"),
                "adx_exhausted": conditions.get("adx_exhausted"),
                "choppiness": conditions.get("choppiness"),
                "bull_conviction_fading": conditions.get("bull_conviction_fading"),
                "bear_conviction_fading": conditions.get("bear_conviction_fading"),
            }
            await get_event_bus().publish(
                "MarketConditionsChangedEvent",
                MarketConditionsChangedEvent(
                    ticker=ticker,
                    conditions=conditions_data,
                    timestamp=datetime.now(pytz.UTC),
                ),
            )

            return {
                "status": "ok",
                "type": "market_conditions",
                "ticker": ticker,
                "opinion": conditions["opinion_score"],
            }

        except Exception as e:  # noqa: BLE001 - webhook handler must not crash
            log_error(f"Error storing market conditions: {e}")
            return {"status": "error", "type": "market_conditions", "message": str(e)}
