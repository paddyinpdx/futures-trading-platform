"""
Alert Handlers

Handles TradingView alerts for levels, zones, prices, and trade signals.

Event-driven flow for trade alerts:
    1. Handler parses alert → TradeAlertService.store_trade_alert()
    2. TradeAlertService stores alert → publishes TradeAlertStoredEvent
    3. TradeAlertTTSSubscriber → TTS announcement
    4. AlertQualifierSubscriber → qualification → TradeAlertQualifiedEvent
    5. TradeOpeningSubscriber → trade opening decision

Alert routing:
    - TRADE alerts (REV, REVM, MAC, ORB, FVGREV) → TradeAlertService → trade_alerts table
    - CONTEXT alerts (KDL, MPL, MA, etc.) → ContextAlertService → levels/zones/conditions tables
    - PROXIMITY alerts (unknown sources) → LevelProximityAlertService → level_alerts table
"""

import asyncio
from datetime import datetime
from typing import Literal, cast
import pytz

from domain.types import (
    ConditionsInputDict,
    ContextAlertResult,
    ParsedConditionsAlertDict,
    ParsedLevelsAlertDict,
    ParsedSingleLevelAlertDict,
    ParsedZoneAlertDict,
    ParsedZoneFillAlertDict,
    ParsedZonesAlertDict,
    ProximityAlertResultDict,
)
from services.price_cache import SpxPriceCache
from services.alerts._parser import (
    extract_price_from_message,
    parse_context_alert,
    parse_trade_alert,
)

# Backwards compatibility - use new name internally
parse_level_alert = parse_context_alert
from events import (
    ErrorRaisedEvent,
    get_event_bus,
)
from schemas.alerts import TradeAlertInput
from services.alerts import (
    TradeAlertService,
    ContextAlertService,
    LevelProximityAlertService,
)
from utils.logger import log_debug, log_error, log_info
from services.tts_service import select_icons


async def handle_context_alert(
    message: str,
    db_pool,
    trading_engine,
    spx_price_cache: SpxPriceCache,
    kokoro_tts=None,
) -> ContextAlertResult:
    """
    Handle context alert (levels, zones, conditions, prices).

    CONTEXT alerts provide market data used for trade alert qualification.
    No TTS for context alerts, but PRICE alerts trigger trade monitoring
    which may announce exits.

    Args:
        message: Raw alert message from TradingView
        db_pool: Database pool
        trading_engine: Trading engine instance (only for trade monitoring, not storage)
        spx_price_cache: Dict with keys 'price', 'date', 'timestamp' for SPX open price
        kokoro_tts: Kokoro TTS instance for trade exit announcements

    Returns:
        Response dict with status and type
    """
    log_debug(f"DEBUG raw message: {message}")
    parsed = parse_level_alert(message)

    if not parsed:
        return {"status": "ok", "type": "context", "error": "parse failed"}

    source = parsed.get("source", "unknown")
    ticker = parsed.get("ticker", "unknown")

    # Strip "!" from ticker symbols (e.g., "MES1!" -> "MES1")
    ticker = ticker.replace("!", "")

    alert_type = parsed["type"]

    # Log with relevant data for each type (use casts for type-safe key access)
    if alert_type == "price":
        price_log = cast(ParsedSingleLevelAlertDict, parsed)
        log_debug(f"Level Received: {ticker} @ {price_log.get('price')}", "📊")
    elif alert_type == "level":
        level_log = cast(ParsedSingleLevelAlertDict, parsed)
        log_debug(
            f"Level Received: {ticker} | {level_log.get('display_name', level_log.get('name', ''))} @ {level_log.get('price')}",
            "📊",
        )
    elif alert_type == "levels":
        levels_log = cast(ParsedLevelsAlertDict, parsed)
        count = len(levels_log.get("levels", {}))
        log_debug(f"Level Received: {ticker} | {count} from {source}", "📊")
    elif alert_type == "zone":
        zone_log = cast(ParsedZoneAlertDict, parsed)
        zone_type_str = zone_log.get("zone_type", "unknown")
        log_debug(
            f"Level Received: {ticker} | {zone_type_str} {zone_log.get('bottom_price')} - {zone_log.get('top_price')}",
            "📊",
        )
    else:
        log_debug(f"Level Received: {alert_type.upper()} from {source} | {ticker}", "📊")

    if not db_pool:
        return {"status": "ok", "type": "data", "storage": "disabled"}

    # Create context alert service for data storage
    context_service = ContextAlertService(db_pool)

    # Handle active zone updates (FVGACTIVE)
    if parsed["type"] == "zones":
        zones_parsed = cast(ParsedZonesAlertDict, parsed)
        zones = zones_parsed.get("zones", [])
        return await context_service.store_zones_batch(ticker, zones, source, message)

    # Handle zone fill notifications (FVGFILL)
    if parsed["type"] == "zone_fill":
        fill_parsed = cast(ParsedZoneFillAlertDict, parsed)
        zone_type = fill_parsed.get("zone_type")
        top_price = fill_parsed.get("top_price")
        bottom_price = fill_parsed.get("bottom_price")

        if zone_type and top_price is not None and bottom_price is not None:
            return await context_service.invalidate_zone(
                ticker, zone_type, float(top_price), float(bottom_price)
            )
        return {"status": "ok", "type": "zone_fill", "zone_type": zone_type or "unknown"}

    # Handle market conditions (COND alerts)
    if parsed["type"] == "market_conditions":
        cond_parsed = cast(ParsedConditionsAlertDict, parsed)
        # Build typed ConditionsInputDict from parsed data
        conditions: ConditionsInputDict = {
            "opinion_score": int(cond_parsed["opinion_score"]),
            "overextension": str(cond_parsed["overextension"]),
            "momentum_state": str(cond_parsed["momentum_state"]),
            "volatility_percentile": int(cond_parsed["volatility_percentile"]),
            "price_deviation": float(cond_parsed["price_deviation"]),
        }
        # Add optional fields if present
        if "volume_surge" in cond_parsed:
            conditions["volume_surge"] = cond_parsed["volume_surge"]
        if "price_structure" in cond_parsed:
            conditions["price_structure"] = (
                str(cond_parsed["price_structure"]) if cond_parsed["price_structure"] else None
            )
        if "time_multiplier" in cond_parsed:
            conditions["time_multiplier"] = (
                float(cond_parsed["time_multiplier"]) if cond_parsed["time_multiplier"] else None
            )
        if "session_progress" in cond_parsed:
            conditions["session_progress"] = (
                int(cond_parsed["session_progress"]) if cond_parsed["session_progress"] else None
            )
        if "adx" in cond_parsed:
            conditions["adx"] = float(cond_parsed["adx"])
        if "adx_exhausted" in cond_parsed:
            conditions["adx_exhausted"] = cond_parsed["adx_exhausted"]
        if "choppiness" in cond_parsed:
            conditions["choppiness"] = float(cond_parsed["choppiness"])
        if "bull_conviction_fading" in cond_parsed:
            conditions["bull_conviction_fading"] = cond_parsed["bull_conviction_fading"]
        if "bear_conviction_fading" in cond_parsed:
            conditions["bear_conviction_fading"] = cond_parsed["bear_conviction_fading"]

        return await context_service.store_market_conditions(
            ticker=ticker,
            conditions=conditions,
            source=str(parsed["source"]),
            message=message,
        )

    # Handle batch level updates (KDL/MPL/CAG)
    if parsed["type"] == "levels":
        levels_parsed = cast(ParsedLevelsAlertDict, parsed)
        return await context_service.store_levels_batch(
            ticker=ticker,
            levels=levels_parsed.get("levels", {}),
            source=source,
            message=message,
            gap_metadata=levels_parsed.get("gap"),
        )

    # Handle single level updates (MA/RVW/DVW)
    if parsed["type"] == "level":
        level_parsed = cast(ParsedSingleLevelAlertDict, parsed)
        return await context_service.store_level(
            ticker=ticker,
            name=level_parsed["name"],
            price=level_parsed["price"],
            source=source,
            display_name=level_parsed.get("display_name"),
            message=message,
        )

    # Handle zone updates (FVG)
    if parsed["type"] == "zone":
        zone_parsed = cast(ParsedZoneAlertDict, parsed)
        zone_type = zone_parsed.get("zone_type", "unknown")
        top = zone_parsed.get("top_price")
        bottom = zone_parsed.get("bottom_price")

        if top is not None and bottom is not None:
            return await context_service.store_zone(
                ticker, zone_type, float(top), float(bottom), source, message
            )
        return {"status": "ok", "type": "zone", "zone_type": zone_type}

    return {"status": "ok", "type": parsed["type"]}


# Backwards compatibility alias
handle_level_alert = handle_context_alert


async def handle_trade_alert(
    message: str,
    payload,
    db_pool,
    trading_engine,
    kokoro_tts,
    is_approval_required_func,
    icon_info: str = "ℹ️",
) -> dict[str, object]:
    """
    Handle trade alert - parse and store, triggering event-driven flow.

    Routes alerts to appropriate service:
    - TRADE alerts (REV, REVM, MAC, ORB, FVGREV) → TradeAlertService
    - Unknown sources → LevelProximityAlertService

    Event-driven flow for TRADE alerts:
        1. Parse alert message
        2. Store via TradeAlertService → publishes TradeAlertStoredEvent
        3. TradeAlertTTSSubscriber → TTS announcement
        4. AlertQualifierSubscriber → qualification → TradeAlertQualifiedEvent
        5. TradeOpeningSubscriber → trade opening decision

    Args:
        message: Raw alert message
        payload: WebhookPayload object or None (from request parsing)
        db_pool: Database pool
        trading_engine: Trading engine instance (unused - trade decisions via events)
        kokoro_tts: Kokoro TTS instance (unused - TTS handled by subscriber)
        is_approval_required_func: Unused - confirmation handled by subscriber
        icon_info: Default icon for informational alerts

    Returns:
        Response dict with status and parsed data
    """
    # Parse trade alert
    parsed = parse_trade_alert(message)

    # Extract optional fields from payload
    # Handle both dict payloads (backward compatibility) and WebhookPayload Pydantic models
    if payload is not None:
        if isinstance(payload, dict):
            # Dict payload - extract all optional fields
            if payload.get("ticker"):
                parsed["ticker"] = payload["ticker"]
            if payload.get("direction"):
                parsed["direction"] = payload["direction"]
            if payload.get("price"):
                parsed["price"] = float(payload["price"])
            if payload.get("timestamp"):
                parsed["timestamp"] = payload["timestamp"]
        else:
            # WebhookPayload Pydantic model - extract timestamp if present
            if hasattr(payload, "timestamp") and payload.timestamp:
                parsed["timestamp"] = payload.timestamp

    if not parsed.get("price"):
        parsed["price"] = extract_price_from_message(message)

    # Strip "!" from ticker for consistent storage
    parsed_ticker = parsed.get("ticker")
    if not parsed_ticker:
        log_error(f"Alert missing ticker, cannot process: {message}")
        return {
            "status": "ok",
            "parsed": parsed,
            "trade": {"action": "skipped", "reason": "missing ticker"},
        }
    ticker = str(parsed_ticker).replace("!", "")
    icons = select_icons(message)
    source = parsed.get("source")

    # Initialize result (type allows reassignment to various result types)
    result: dict[str, str] | ProximityAlertResultDict = {
        "action": "skipped",
        "reason": "no database pool",
    }

    if not db_pool:
        return {"status": "ok", "parsed": parsed, "trade": result}

    # Track alert variable for error logging
    alert = None

    try:
        # Route based on alert source
        if not source:
            # No source - skip storage (likely manual TV alert)
            log_debug(f"Skipping alert with unknown source: {message}")
            result = {"action": "skipped", "reason": "unknown source"}

        elif source.upper() in ("REV", "REVM", "ORB", "FVGREV"):
            # Reversal/ORB/FVGREV alerts - store as trade alerts (event-driven flow)
            direction = parsed.get("direction")
            price = parsed.get("price")
            if direction and direction in ("bullish", "bearish") and price is not None:
                # Parse timestamp if string, pass through if datetime
                ts_raw = parsed.get("timestamp")
                ts_value: datetime | None = None
                if isinstance(ts_raw, datetime):
                    ts_value = ts_raw
                elif isinstance(ts_raw, str):
                    ts_value = datetime.fromisoformat(ts_raw)
                alert = TradeAlertInput(
                    ticker=ticker,
                    source=source,
                    message=message,
                    direction=cast(Literal["bullish", "bearish"], direction),
                    price=float(price),
                    icons=icons,
                    timestamp=ts_value,
                )
                trade_alert_service = TradeAlertService(db_pool)
                alert_id, is_new = await trade_alert_service.store_trade_alert(alert)
                result = {
                    "action": "stored" if is_new else "duplicate",
                    "alert_id": str(alert_id),
                }
                log_debug(f"Stored {source} alert: {alert_id} (new={is_new})")
            else:
                # Malformed alert
                log_info(f"Skipping malformed {source} alert: {message}", "⚠️")
                result = {"action": "skipped", "reason": f"malformed {source} alert"}

        elif source.upper() == "MAC":
            # MAC alerts (Golden Cross, Death Cross) - store as trade alerts
            direction = parsed.get("direction")
            price = parsed.get("price")
            if not direction or direction not in ("bullish", "bearish") or price is None:
                log_info(f"Skipping malformed MAC alert: {message}", "⚠️")
                return {"status": "ok", "action": "skipped", "reason": "malformed MAC alert"}
            # Parse timestamp if string, pass through if datetime
            mac_ts_raw = parsed.get("timestamp")
            mac_ts_value: datetime | None = None
            if isinstance(mac_ts_raw, datetime):
                mac_ts_value = mac_ts_raw
            elif isinstance(mac_ts_raw, str):
                mac_ts_value = datetime.fromisoformat(mac_ts_raw)
            alert = TradeAlertInput(
                ticker=ticker,
                source=source,
                message=message,
                direction=cast(Literal["bullish", "bearish"], direction),
                price=float(price),
                icons=icons,
                timestamp=mac_ts_value,
            )
            trade_alert_service = TradeAlertService(db_pool)
            alert_id, is_new = await trade_alert_service.store_trade_alert(alert)
            result = {
                "action": "stored" if is_new else "duplicate",
                "alert_id": str(alert_id),
            }
            log_debug(f"Stored MAC alert: {ticker} @ {parsed.get('price')}")

        else:
            # Other sources - store as proximity alerts (informational)
            proximity_service = LevelProximityAlertService(db_pool)
            price = float(parsed.get("price") or 0)
            result = await proximity_service.store_proximity_alert(
                ticker=ticker,
                source=source,
                price=price,
                message=message,
                icons=icons,
            )

    except Exception as e:  # noqa: BLE001 - webhook handler must not crash
        error_msg = f"Failed to store alert: {e}"
        log_error(error_msg)
        if alert:
            log_error(f"Alert data: {alert}")

        # Publish error event
        asyncio.create_task(
            get_event_bus().publish(
                "ErrorRaisedEvent",
                ErrorRaisedEvent(
                    message=error_msg,
                    timestamp=datetime.now(pytz.UTC),
                    context="alert_processing",
                ),
            )
        )
        result = {"action": "error", "reason": str(e)}

    return {"status": "ok", "parsed": parsed, "trade": result}
