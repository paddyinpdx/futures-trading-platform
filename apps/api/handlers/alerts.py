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
import pytz

from domain.types import (
    ConditionsInputDict,
    ContextAlertResult,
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

# Default raw_score for MAC alerts (MA Cross alerts have no score in message)
MAC_DEFAULT_RAW_SCORE = 75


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

    # Log with relevant data for each type
    if alert_type == "price":
        log_debug(f"Level Received: {ticker} @ {parsed['price']}", "📊")
    elif alert_type == "level":
        log_debug(
            f"Level Received: {ticker} | {parsed.get('display_name', parsed['name'])} @ {parsed['price']}",
            "📊",
        )
    elif alert_type == "levels":
        count = len(parsed.get("levels", {}))
        log_debug(f"Level Received: {ticker} | {count} from {source}", "📊")
    elif alert_type == "zone":
        zone_type = parsed.get("zone_type", "unknown")
        log_debug(
            f"Level Received: {ticker} | {zone_type} {parsed.get('bottom_price')} - {parsed.get('top_price')}",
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
        zones = parsed.get("zones", [])
        return await context_service.store_zones_batch(ticker, zones, source, message)

    # Handle zone fill notifications (FVGFILL)
    if parsed["type"] == "zone_fill":
        zone_type = parsed.get("zone_type")
        top_price = parsed.get("top_price")
        bottom_price = parsed.get("bottom_price")

        if zone_type and top_price is not None and bottom_price is not None:
            return await context_service.invalidate_zone(
                ticker, zone_type, float(top_price), float(bottom_price)
            )
        return {"status": "ok", "type": "zone_fill", "zone_type": zone_type or "unknown"}

    # Handle market conditions (from conditions-0dte indicator)
    if parsed["type"] == "market_conditions":
        # Build typed ConditionsInputDict from parsed data
        conditions: ConditionsInputDict = {
            "opinion_score": int(parsed["opinion_score"]),
            "overextension": str(parsed["overextension"]),
            "momentum_state": str(parsed["momentum_state"]),
            "volatility_percentile": int(parsed["volatility_percentile"]),
            "price_deviation": float(parsed["price_deviation"]),
        }
        # Add optional fields if present
        if "volume_surge" in parsed:
            conditions["volume_surge"] = (
                str(parsed["volume_surge"]) if parsed["volume_surge"] else None
            )
        if "price_structure" in parsed:
            conditions["price_structure"] = (
                str(parsed["price_structure"]) if parsed["price_structure"] else None
            )
        if "time_multiplier" in parsed:
            conditions["time_multiplier"] = (
                float(parsed["time_multiplier"]) if parsed["time_multiplier"] else None
            )
        if "session_progress" in parsed:
            conditions["session_progress"] = (
                str(parsed["session_progress"]) if parsed["session_progress"] else None
            )

        return await context_service.store_market_conditions(
            ticker=ticker,
            conditions=conditions,
            source=str(parsed["source"]),
            message=message,
        )

    # Handle batch level updates (KDL/MPL/CAG)
    if parsed["type"] == "levels":
        return await context_service.store_levels_batch(
            ticker=ticker,
            levels=parsed.get("levels", {}),
            source=source,
            message=message,
            gap_metadata=parsed.get("gap"),
        )

    # Handle single level updates (MA/RVW/DVW)
    if parsed["type"] == "level":
        return await context_service.store_level(
            ticker=ticker,
            name=parsed["name"],
            price=parsed["price"],
            source=source,
            display_name=parsed.get("display_name"),
            message=message,
        )

    # Handle zone updates (FVG)
    if parsed["type"] == "zone":
        zone_type = parsed.get("zone_type", "unknown")
        top = parsed.get("top_price")
        bottom = parsed.get("bottom_price")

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
            if payload.get("raw_score"):
                parsed["raw_score"] = int(payload["raw_score"])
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
    ticker = (parsed_ticker or "SPX").replace("!", "")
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
            if direction and price is not None:
                alert = TradeAlertInput(
                    ticker=ticker,
                    source=source,
                    message=message,
                    direction=direction,
                    raw_score=parsed.get("raw_score") or 0,
                    price=float(price),
                    icons=icons,
                    timestamp=parsed.get("timestamp"),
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
            # MAC alerts have no raw_score in message - use default constant
            direction = parsed.get("direction")
            price = parsed.get("price")
            if not direction or price is None:
                log_info(f"Skipping malformed MAC alert: {message}", "⚠️")
                return {"status": "ok", "action": "skipped", "reason": "malformed MAC alert"}
            alert = TradeAlertInput(
                ticker=ticker,
                source=source,
                message=message,
                direction=direction,
                raw_score=MAC_DEFAULT_RAW_SCORE,
                price=float(price),
                icons=icons,
                timestamp=parsed.get("timestamp"),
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
