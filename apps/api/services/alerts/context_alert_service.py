"""
Context Alert Service - Handles CONTEXT alerts (market data updates)

Stores market context data used for trade alert qualification:
- Levels (KDL, MPL, MA, RVW, DVW) → levels table
- Zones (FVG, FVGACTIVE, FVGFILL) → zones table
- Conditions (COND) → conditions table
- Gaps (CAG) → gaps table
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

from domain.types import (
    ConditionsInputDict,
    ContextAlertResult,
    GapMetadataDict,
    JsonValue,
    ZoneBatchItemDict,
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
    - FVG: Fair Value Gap (single zone)
    - FVGACTIVE: FVG batch update (all active zones)
    - FVGFILL: FVG fill notification (zone invalidation)
    - COND: Market conditions (opinion score, momentum, volatility)
    - CAG: Close and Gap (gap distance and fill price)
    - PRICE: Price updates (for trade monitoring, in-memory only)

    Storage tables:
    - levels: price levels (KDL, MPL, MA, RVW, DVW)
    - zones: FVG zones
    - conditions: market conditions
    - gaps: gap metadata (from CAG)
    """

    def __init__(self, db_pool: asyncpg.Pool, timezone: str = "America/Los_Angeles"):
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
        Store a batch of levels (KDL, MPL, CAG).

        Args:
            ticker: Ticker symbol
            levels: Dict of level_name -> {price, display_name} or level_name -> price
            source: Alert source (KDL, MPL, CAG)
            message: Original alert message
            gap_metadata: Optional gap info from CAG alerts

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

        # Store gap metadata if present (from CAG alerts)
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
        Store a single zone (FVG).

        Args:
            ticker: Ticker symbol
            zone_type: Zone type (e.g., "bull_fvg", "bear_fvg")
            top_price: Top of zone
            bottom_price: Bottom of zone
            source: Alert source (FVG)
            message: Original alert message

        Returns:
            Response dict with status
        """
        await self.alert_repo.store_zone(
            ticker, zone_type, top_price, bottom_price, source, message
        )
        log_info(f"Level Received: {ticker} | {zone_type} zone {bottom_price} - {top_price}", "📊")
        return {"status": "ok", "type": "zone", "zone_type": zone_type}

    async def store_zones_batch(
        self,
        ticker: str,
        zones: list[ZoneBatchItemDict],
        source: str,
        message: str = "",
    ) -> ContextAlertResult:
        """
        Store a batch of zones (FVGACTIVE).

        Args:
            ticker: Ticker symbol
            zones: List of zone dicts with zone_type, top_price, bottom_price
            source: Alert source (FVG)
            message: Original alert message

        Returns:
            Response dict with count
        """
        stored = 0
        for zone in zones:
            await self.alert_repo.store_zone(
                ticker,
                zone["zone_type"],
                zone["top_price"],
                zone["bottom_price"],
                source,
                message,
            )
            stored += 1

        log_info(f"Level Received: {ticker} | {stored} zones from {source}", "📊")
        return {"status": "ok", "type": "zones", "count": stored}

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
        log_info(f"Zone Filled: {ticker} | {zone_type} {bottom_price} - {top_price}", "✓")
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
            source: Alert source (conditions-0dte)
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
            conditions_data = {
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
