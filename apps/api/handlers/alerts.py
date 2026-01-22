"""
Alert Handlers

Handles TradingView alerts for levels, zones, prices, and trade signals.

Event-driven flow for trade alerts:
    1. Handler parses alert → AlertService.store_trade_alert()
    2. AlertService stores alert → publishes TradeAlertStoredEvent
    3. TradeAlertTTSSubscriber → TTS announcement
    4. AlertQualifierSubscriber → qualification → TradeAlertQualifiedEvent
    5. TradeOpeningSubscriber → trade opening decision
"""

import asyncio
from datetime import datetime

import pytz

from services.alerts._parser import (
    extract_price_from_message,
    parse_level_alert,
    parse_trade_alert,
)
from events import (
    ErrorRaisedEvent,
    MarketConditionsChangedEvent,
    get_event_bus,
)
from repositories.alerts import AlertRepository
from services.alerts import AlertService
from utils.broadcaster import send_to_frontend
from utils.logger import log_debug, log_error, log_info
from utils.speech import select_icons


async def handle_level_alert(
    message: str,
    db_pool,
    trading_engine,
    spx_price_cache: dict,
    kokoro_tts=None,
) -> dict:
    """
    Handle level alert (levels, zones, prices) - no TTS for levels, but PRICE
    alerts trigger trade monitoring which may announce exits.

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

    # Create alert repository for data storage operations
    alert_repo = AlertRepository(db_pool) if db_pool else None

    if not parsed:
        return {"status": "ok", "type": "level", "error": "parse failed"}

    source = parsed.get("source", "unknown")
    ticker = parsed.get("ticker", "unknown")

    # Strip "!" from ticker symbols (e.g., "MES1!" -> "MES1")
    # This ensures consistency in database storage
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

    # Handle active zone updates (FVGACTIVE)
    if parsed["type"] == "zones":
        zones = parsed.get("zones", [])
        stored = 0
        for zone in zones:
            await alert_repo.store_zone(
                ticker, zone["zone_type"], zone["top_price"], zone["bottom_price"], source, message
            )
            stored += 1

        log_info(f"Level Received: {ticker} | {stored} zones from {source}", "📊")
        return {"status": "ok", "type": "zones", "count": stored}

    # Handle zone fill notifications (FVGFILL)
    if parsed["type"] == "zone_fill":
        zone_type = parsed.get("zone_type")
        top_price = parsed.get("top_price")
        bottom_price = parsed.get("bottom_price")

        # Invalidate the zone in the database
        await db_pool.execute(
            """
            UPDATE zones
            SET invalidated_at = NOW()
            WHERE ticker = $1
              AND name = $2
              AND top_price = $3
              AND bottom_price = $4
              AND invalidated_at IS NULL
        """,
            ticker,
            zone_type,
            top_price,
            bottom_price,
        )

        log_info(f"Zone Filled: {ticker} | {zone_type} {bottom_price} - {top_price}", "✓")
        return {"status": "ok", "type": "zone_fill", "zone_type": zone_type}

    else:
        log_debug(f"Level Received: {alert_type.upper()} from {source} | {ticker}", "📊")

    if not alert_repo:
        return {"status": "ok", "type": "data", "storage": "disabled"}

    # Handle market conditions (from conditions-0dte indicator)
    if parsed["type"] == "market_conditions":
        try:
            await db_pool.execute(
                """
                INSERT INTO market_conditions
                (ticker, opinion_score, overextension, momentum_state, volatility_percentile, price_deviation,
                 volume_surge, price_structure, time_multiplier, session_progress, source, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            """,
                ticker,
                parsed["opinion_score"],
                parsed["overextension"],
                parsed["momentum_state"],
                parsed["volatility_percentile"],
                parsed["price_deviation"],
                parsed.get("volume_surge"),
                parsed.get("price_structure"),
                parsed.get("time_multiplier"),
                parsed.get("session_progress"),
                parsed["source"],
                message,
            )

            log_debug(
                f"Conditions Received: {ticker} | Opinion: {parsed['opinion_score']} | Mom: {parsed['momentum_state']} | Vol: {parsed['volatility_percentile']}%ile",
                "📊",
            )

            # Publish market conditions event (triggers WebSocket broadcast)
            conditions_data = {
                "ticker": ticker,
                "opinion_score": parsed["opinion_score"],
                "overextension": parsed["overextension"],
                "momentum_state": parsed["momentum_state"],
                "volatility_percentile": parsed["volatility_percentile"],
                "price_deviation": parsed["price_deviation"],
                "volume_surge": parsed.get("volume_surge"),
                "price_structure": parsed.get("price_structure"),
                "time_multiplier": parsed.get("time_multiplier"),
                "session_progress": parsed.get("session_progress"),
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
                "opinion": parsed["opinion_score"],
            }

        except Exception as e:
            log_error(f"Error storing market conditions: {e}")
            return {"status": "error", "type": "market_conditions", "message": str(e)}

    # Handle batch level updates (KDL/MPL/STATIC/DYNAMIC)
    if parsed["type"] == "levels":
        for name, level_data in parsed.get("levels", {}).items():
            # Handle both old format (price only) and new format (dict with price and display_name)
            if isinstance(level_data, dict):
                price = level_data["price"]
                display_name = level_data.get("display_name")
            else:
                price = level_data
                display_name = None
            await alert_repo.store_level(ticker, name, price, source, display_name, message)

        # Store gap metadata if present
        gap_metadata = parsed.get("gap")
        if gap_metadata:
            distance = gap_metadata.get("distance")
            direction = gap_metadata.get("direction")
            fill_price = gap_metadata.get("fill_price")
            if distance and direction and fill_price:
                await alert_repo.store_gap(ticker, distance, direction, fill_price, message)
                # Broadcast gap update to WebSocket clients
                gap_message = {
                    "ticker": ticker,
                    "distance": float(distance),
                    "direction": direction,
                    "fill_price": float(fill_price),
                    "created_at": datetime.now(pytz.UTC).isoformat(),
                }
                asyncio.create_task(send_to_frontend("GapDetectedEvent", gap_message))

        log_debug(f"Stored {len(parsed.get('levels', {}))} levels for {ticker}")
        return {"status": "ok", "type": "levels", "count": len(parsed.get("levels", {}))}

    # Handle single level updates (MA/RVW/DVW)
    if parsed["type"] == "level":
        name = parsed["name"]
        price = parsed["price"]
        display_name = parsed.get("display_name", name)

        await alert_repo.store_level(ticker, name, price, source, display_name, message)

        log_debug(f"Stored {source} level: {display_name} = {price}")
        return {"status": "ok", "type": "level", "name": name, "price": price}

    # Handle OAG (Open and Gap) alerts - LEGACY support (deprecated, use CAG)
    if source == "OAG" and "open" in parsed:
        open_price = parsed.get("open")

        # Store opening price in underlying_prices table (idempotent - ignore duplicates)
        await db_pool.execute(
            """
            INSERT INTO prices (created_at, ticker, price, timeframe, source)
            VALUES (NOW(), $1, $2, $3, $4)
            ON CONFLICT (ticker, created_at, source) DO NOTHING
        """,
            ticker,
            open_price,
            None,
            "TV-OAG",
        )

        # Update in-memory caches
        if ticker == "SPX":
            spx_price_cache["price"] = open_price
            tz = pytz.timezone("America/Los_Angeles")
            spx_price_cache["date"] = datetime.now(tz).date()
            spx_price_cache["timestamp"] = datetime.now(pytz.UTC)

        # Log opening price
        log_info(f"Price update: {ticker} Open ${open_price:.2f} TV-OAG (LEGACY)")

        # Continue processing for gap metadata (levels/gaps are handled above)
        return {"status": "ok", "type": "open_price", "ticker": ticker, "price": open_price}

    # Handle zone updates (FVG)
    if parsed["type"] == "zone":
        zone_type = parsed.get("zone_type", "unknown")
        top = parsed.get("top_price")
        bottom = parsed.get("bottom_price")

        await alert_repo.store_zone(ticker, zone_type, top, bottom, source, message)

        log_info(f"Level Received: {ticker} | {zone_type} zone {bottom} - {top}", "📊")
        return {"status": "ok", "type": "zone", "zone_type": zone_type}

    return {"status": "ok", "type": parsed["type"]}


async def handle_trade_alert(
    message: str,
    payload,
    db_pool,
    trading_engine,
    kokoro_tts,
    is_approval_required_func,
    icon_info: str = "ℹ️",
) -> dict:
    """
    Handle trade alert - parse and store, triggering event-driven flow.

    Event-driven flow:
        1. Parse alert message
        2. Store via AlertService → publishes TradeAlertStoredEvent
        3. TradeAlertTTSSubscriber → TTS announcement
        4. AlertQualifierSubscriber → qualification → TradeAlertQualifiedEvent
        5. TradeOpeningSubscriber → trade opening decision

    Args:
        message: Raw alert message
        payload: WebhookPayload object or None (from request parsing)
        db_pool: Database pool
        trading_engine: Trading engine instance (used for level_alerts only)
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
            if payload.get("confidence"):
                parsed["confidence"] = int(payload["confidence"])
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

    # Build alert dict for storage
    alert = {
        "ticker": ticker,
        "source": parsed.get("source"),
        "message": message,
        "direction": parsed.get("direction"),
        "confidence": parsed.get("confidence") or 0,
        "price": parsed.get("price"),
        "icons": icons,
        "timestamp": parsed.get("timestamp"),
    }

    # Initialize result
    result = {"action": "skipped", "reason": "no database pool"}

    if not db_pool:
        return {"status": "ok", "parsed": parsed, "trade": result}

    try:
        source = parsed.get("source")

        # Route based on alert type
        if not source:
            # No source - skip storage (likely manual TV alert)
            log_debug(f"Skipping alert with unknown source: {message}")
            result = {"action": "skipped", "reason": "unknown source"}

        elif source.upper() in ("REV", "REVM"):
            # Reversal alerts - store as trade alerts (event-driven flow)
            if parsed.get("direction") and parsed.get("price"):
                alert_service = AlertService(db_pool)
                alert_id, is_new = await alert_service.store_trade_alert(alert)
                result = {
                    "action": "stored" if is_new else "duplicate",
                    "alert_id": str(alert_id),
                }
                log_debug(f"Stored REV alert: {alert_id} (new={is_new})")
            else:
                # Malformed reversal alert
                log_info(f"Skipping malformed reversal alert: {message}", "⚠️")
                result = {"action": "skipped", "reason": "malformed reversal alert"}

        elif source.upper() == "MAC":
            # MAC alerts (Golden Cross, Death Cross) - store as trade alerts
            alert["confidence"] = 0  # MAC alerts are informational
            alert_service = AlertService(db_pool)
            alert_id, is_new = await alert_service.store_trade_alert(alert)
            result = {
                "action": "stored" if is_new else "duplicate",
                "alert_id": str(alert_id),
            }
            log_debug(f"Stored MAC alert: {ticker} @ {parsed.get('price')}")

        else:
            # Other sources - store as level alerts (informational)
            if db_pool:
                alert_repo = AlertRepository(db_pool)
                level_name = _extract_level_name(message)
                proximity_type = _extract_proximity_type(message)
                price = float(parsed.get("price") or 0)

                alert_id = await alert_repo.store_level_alert(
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
                result = {
                    "action": "stored",
                    "reason": "informational alert (level_alerts)",
                    "alert_id": str(alert_id),
                }
            else:
                result = {"action": "skipped", "reason": "no database pool"}

    except Exception as e:
        error_msg = f"Failed to store alert: {e}"
        log_error(error_msg)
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
