"""
Alert Handlers

Handles TradingView alerts for levels, zones, prices, and trade signals.
"""

import asyncio
from datetime import datetime, time

import pytz

# SPX Regular Trading Hours (Pacific Time)
SPX_RTH_OPEN = time(6, 30)  # 6:30 AM PT
SPX_RTH_CLOSE = time(13, 0)  # 1:00 PM PT


class RTHValidationError(Exception):
    """Raised when an SPX alert has a timestamp outside regular trading hours."""

    pass


def validate_spx_rth(ticker: str, timestamp_str: str | None) -> None:
    """
    Validate that SPX alerts are within regular trading hours.

    Args:
        ticker: The ticker symbol
        timestamp_str: ISO format timestamp string (optional)

    Raises:
        RTHValidationError: If SPX alert is outside RTH (6:30 AM - 1:00 PM PT)
    """
    if ticker != "SPX" or not timestamp_str:
        return  # No validation needed

    try:
        # Parse the ISO timestamp
        if isinstance(timestamp_str, str):
            # Handle ISO format with or without timezone
            if timestamp_str.endswith("Z"):
                timestamp_str = timestamp_str[:-1] + "+00:00"
            dt = datetime.fromisoformat(timestamp_str)
        else:
            dt = timestamp_str

        # Convert to Pacific Time
        pt_tz = pytz.timezone("America/Los_Angeles")
        if dt.tzinfo is None:
            # Assume UTC if no timezone
            dt = pytz.UTC.localize(dt)
        dt_pt = dt.astimezone(pt_tz)

        alert_time = dt_pt.time()

        if alert_time < SPX_RTH_OPEN or alert_time >= SPX_RTH_CLOSE:
            formatted_time = dt_pt.strftime("%I:%M %p PT")
            raise RTHValidationError(
                f"SPX alerts are only valid during regular trading hours "
                f"(6:30 AM - 1:00 PM PT). Received: {formatted_time}"
            )
    except RTHValidationError:
        raise
    except Exception:
        # If we can't parse the timestamp, skip validation
        pass


from core.alert_parser import (
    extract_price_from_message,
    parse_level_alert,
    parse_trade_alert,
)
from utils.broadcaster import (
    broadcast_alert_update,
    broadcast_conditions_update,
    broadcast_error,
    broadcast_gap_detected,
    broadcast_json,
    broadcast_positions_snapshot,
    broadcast_price_update,
    broadcast_trade_update,
)
from utils.logger import log_debug, log_error, log_info
from utils.speech import process_and_broadcast_alert, select_icons, select_voice


async def handle_level_alert(
    message: str,
    db_pool,
    trading_engine,
    underlying_prices_cache: dict,
    spx_price_cache: dict,
    kokoro_tts=None,
) -> dict:
    """
    Handle level alert (levels, zones, prices) - no TTS for levels, but PRICE
    alerts trigger trade monitoring which may announce exits.

    Args:
        message: Raw alert message from TradingView
        db_pool: Database pool
        trading_engine: Trading engine instance
        underlying_prices_cache: Cache for underlying prices
        spx_price_cache: Dict with keys 'price', 'date', 'timestamp' for SPX open price
        kokoro_tts: Kokoro TTS instance for trade exit announcements

    Returns:
        Response dict with status and type
    """
    log_debug(f"DEBUG raw message: {message}")
    parsed = parse_level_alert(message)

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
            await trading_engine.store_zone(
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

    if not trading_engine:
        return {"status": "ok", "type": "data", "trading": "disabled"}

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

            # Broadcast via WebSocket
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
                "timestamp": datetime.now(pytz.UTC).isoformat(),
            }
            asyncio.create_task(broadcast_conditions_update(conditions_data))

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
            await trading_engine.store_level(ticker, name, price, source, display_name, message)

        # Store gap metadata if present
        gap_metadata = parsed.get("gap")
        if gap_metadata:
            distance = gap_metadata.get("distance")
            direction = gap_metadata.get("direction")
            fill_price = gap_metadata.get("fill_price")
            if distance and direction and fill_price:
                await trading_engine.store_gap(ticker, distance, direction, fill_price, message)
                # Broadcast gap update to WebSocket clients
                gap_message = {
                    "ticker": ticker,
                    "distance": float(distance),
                    "direction": direction,
                    "fill_price": float(fill_price),
                    "created_at": datetime.now(pytz.UTC).isoformat(),
                }
                asyncio.create_task(broadcast_gap_detected(gap_message))

        log_debug(f"Stored {len(parsed.get('levels', {}))} levels for {ticker}")
        return {"status": "ok", "type": "levels", "count": len(parsed.get("levels", {}))}

    # Handle single level updates (MA/RVW/DVW)
    if parsed["type"] == "level":
        name = parsed["name"]
        price = parsed["price"]
        display_name = parsed.get("display_name", name)

        await trading_engine.store_level(ticker, name, price, source, display_name, message)

        log_debug(f"Stored {source} level: {display_name} = {price}")
        return {"status": "ok", "type": "level", "name": name, "price": price}

    # Handle OAG (Open and Gap) alerts - LEGACY support (deprecated, use CAG)
    if source == "OAG" and "open" in parsed:
        open_price = parsed.get("open")

        # Store opening price in underlying_prices table (idempotent - ignore duplicates)
        await db_pool.execute(
            """
            INSERT INTO underlying_prices (created_at, ticker, price, timeframe, source)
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

    # Handle PRICE alerts from TradingView price.pine indicator
    # Used for MES1! and MNQ1! streaming (SPX uses options quotes API)
    if parsed["type"] == "price":
        price = parsed.get("price")
        timeframe = parsed.get("timeframe", "")

        # Update price cache if this is a tracked ticker
        if ticker in underlying_prices_cache:
            underlying_prices_cache[ticker]["price"] = price
            underlying_prices_cache[ticker]["last_update"] = datetime.now(pytz.UTC)

            # Store in database
            await db_pool.execute(
                """
                INSERT INTO underlying_prices (created_at, ticker, price, timeframe, source)
                VALUES (NOW(), $1, $2, $3, $4)
            """,
                ticker,
                price,
                timeframe or None,
                "TV-PRICE",
            )

            # Broadcast to WebSocket clients
            await broadcast_price_update(ticker, price)

            # Log price update
            tf_str = f" {timeframe}" if timeframe else ""
            log_info(f"Price update: {ticker}{tf_str} ${price:.2f} TV-PRICE")

            # Event-driven trade monitoring: check exits on every price update
            if trading_engine and trading_engine.is_market_hours():
                closed_trades = []

                # Check pending limit orders
                triggered = await trading_engine.check_pending_trades(ticker, price)
                if triggered:
                    for trade in triggered:
                        log_info(
                            f"Limit order triggered: {trade['option_type'].upper()} {trade['strike']}",
                            "⚡",
                        )
                        if kokoro_tts:
                            msg = await trading_engine.format_trade_open_for_tts(trade)
                            voice = select_voice(msg)
                            asyncio.create_task(
                                process_and_broadcast_alert(kokoro_tts, msg, voice, "⚡")
                            )

                # Check simulation trades (price-based exit conditions)
                closed = await trading_engine.check_open_trades(ticker, price)
                closed_trades.extend(closed)

                # Check live trades (broker order status)
                live_closed = await trading_engine.check_live_trades(ticker)
                closed_trades.extend(live_closed)

                # Announce closed trades
                if closed_trades:
                    log_info(
                        f"Trade monitor: Price ${price:.2f} triggered {len(closed_trades)} exit(s)"
                    )
                    for trade in closed_trades:
                        # Broadcast trade update so frontend can update UI
                        await broadcast_trade_update(trade)

                        msg = trading_engine.format_trade_close_for_tts(trade)
                        log_info(f"TTS: {msg}", "🔊")
                        if kokoro_tts:
                            icons = select_icons(msg)
                            voice = select_voice(msg)
                            asyncio.create_task(
                                process_and_broadcast_alert(kokoro_tts, msg, voice, icons)
                            )

                # Broadcast position updates on SPX price changes (for live position tracking)
                # This ensures the frontend gets real-time P&L updates
                if ticker == "SPX":
                    await broadcast_positions_snapshot(db_pool, trading_engine)

            return {"status": "ok", "type": "price", "ticker": ticker, "price": price}
        else:
            log_debug(f"PRICE alert for untracked ticker (ignored): {ticker} @ {price}")
            return {"status": "ok", "type": "price_ignored", "ticker": ticker}

    # Handle zone updates (FVG)
    if parsed["type"] == "zone":
        zone_type = parsed.get("zone_type", "unknown")
        top = parsed.get("top_price")
        bottom = parsed.get("bottom_price")

        await trading_engine.store_zone(ticker, zone_type, top, bottom, source, message)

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
    Handle trade alert - TTS + potential trade.

    Args:
        message: Raw alert message
        payload: WebhookPayload object or None (from request parsing)
        db_pool: Database pool
        trading_engine: Trading engine instance
        kokoro_tts: Kokoro TTS instance
        is_approval_required_func: Function that returns whether approval is required
        icon_info: Default icon for informational alerts

    Returns:
        Response dict with status, parsed data, and trade result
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

    # Extract ticker early for RTH validation
    # Strip "!" from ticker for consistent storage
    ticker = (parsed.get("ticker") or "SPX").replace("!", "")

    # Validate SPX alerts are within regular trading hours BEFORE TTS
    # This raises RTHValidationError for SPX alerts outside 6:30 AM - 1:00 PM PT
    validate_spx_rth(ticker, parsed.get("timestamp"))

    # Get voice from payload if available (only for dict payloads)
    requested_voice = None
    if payload is not None and isinstance(payload, dict):
        requested_voice = payload.get("voice")
    voice = select_voice(message, requested_voice)
    icons = select_icons(message)

    log_info(f"Alert Received: {message}", icons)

    # Broadcast TTS
    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, message, voice, icons))

    # Process for trading
    trade_result = {"action": "skipped", "reason": "trading disabled or missing data"}

    alert = {
        "ticker": ticker,
        "source": parsed.get("source"),
        "message": message,
        "direction": parsed.get("direction"),
        "confidence": parsed.get("confidence") or 0,  # Default to 0 if None (informational alerts)
        "price": parsed.get("price"),
        "alert_type": "trade_alert",
        "icons": icons,
        "timestamp": parsed.get("timestamp"),  # Custom timestamp for manual/historical alerts
    }

    # Store alert if trading engine is available
    alert_id = None
    if trading_engine:
        try:
            # Only process as trade signal if it has confidence (i.e., reversal signals)
            # Informational alerts (Golden Cross, etc.) have no confidence and are stored to level_alerts
            if (
                parsed.get("direction")
                and parsed.get("price")
                and parsed.get("confidence") is not None
            ):
                trade_result = await trading_engine.process_trade_alert(
                    alert, require_approval=is_approval_required_func()
                )
                alert_id = trade_result.get("alert_id")
            else:
                # Check if source is identifiable
                source = parsed.get("source")
                if not source:
                    # Log but don't store alerts with unknown source (likely manual TV alerts)
                    log_info(f"Skipping storage for alert with unknown source: {message}", "ℹ️")
                    trade_result = {"action": "skipped", "reason": "unknown source (not stored)"}
                elif source.upper() in ("REV", "REVM"):
                    # REV/REVM are reversal trade signals - if they got here, they're malformed
                    # (missing direction, price, or confidence). Don't store as level alerts.
                    log_info(
                        f"Skipping malformed reversal alert (missing required fields): {message}",
                        "⚠️",
                    )
                    trade_result = {"action": "skipped", "reason": "malformed reversal alert"}
                else:
                    # Store informational alert to level_alerts
                    # Extract level name from message (e.g., "Golden Cross", "Death Cross", "Settlement", etc.)
                    level_name = "unknown"
                    msg_lower = message.lower()

                    if "golden cross" in msg_lower:
                        level_name = "golden_cross"
                    elif "death cross" in msg_lower:
                        level_name = "death_cross"
                    elif "settlement" in msg_lower:
                        level_name = "settlement"
                    elif "vwap" in msg_lower:
                        # Extract specific VWAP type
                        if "2d vwap" in msg_lower or "2-day vwap" in msg_lower:
                            level_name = "vwap_2d"
                        elif "weekly vwap" in msg_lower:
                            level_name = "vwap_weekly"
                        elif "monthly vwap" in msg_lower:
                            level_name = "vwap_monthly"
                        elif "quarterly vwap" in msg_lower:
                            level_name = "vwap_quarterly"
                        elif "yearly vwap" in msg_lower:
                            level_name = "vwap_yearly"
                        elif "alt vwap" in msg_lower or "alternate vwap" in msg_lower:
                            level_name = "vwap_alt"
                        else:
                            level_name = "vwap_daily"
                    elif "halfback" in msg_lower or "hb" in msg_lower:
                        level_name = "halfback"
                    elif "high" in msg_lower:
                        level_name = "high"
                    elif "low" in msg_lower:
                        level_name = "low"
                    else:
                        # Extract first significant word as level name
                        words = [
                            w
                            for w in msg_lower.split()
                            if len(w) > 3 and w not in ["the", "and", "for", "with"]
                        ]
                        if words:
                            level_name = words[0]

                    # Determine proximity type from message
                    proximity_type = "near"
                    if "cross" in msg_lower:
                        proximity_type = "cross"
                    elif "broke" in msg_lower or "break" in msg_lower:
                        proximity_type = "break"
                    elif "approach" in msg_lower:
                        proximity_type = "near"
                    elif "reclaim" in msg_lower:
                        proximity_type = "reclaim"

                    price = float(parsed.get("price") or 0)
                    alert_id = await trading_engine.store_level_alert(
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
                    trade_result = {
                        "action": "stored",
                        "reason": "informational alert (level_alerts)",
                        "alert_id": str(alert_id),
                    }
        except Exception as e:
            error_msg = f"Failed to store alert: {e}"
            log_error(error_msg)
            log_error(f"Alert data: {alert}")
            log_error(f"Parsed data: {parsed}")
            # Broadcast error to WebSocket clients
            asyncio.create_task(broadcast_error(error_msg))
            trade_result = {"action": "error", "reason": str(e)}

        # Broadcast alert to WebSocket clients
        if alert_id:
            alert["id"] = str(alert_id)
            alert["icons"] = icons
            await broadcast_alert_update(alert)

    if trade_result.get("action") == "opened":
        trade = trade_result.get("trade", {})

        # Broadcast trade update to WebSocket clients
        await broadcast_trade_update(trade)

        # Broadcast complete positions snapshot
        await broadcast_positions_snapshot(db_pool, trading_engine)

        msg = await trading_engine.format_trade_open_for_tts(trade)
        asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "🎯"))

    elif trade_result.get("action") == "requires_confirmation":
        # Broadcast confirmation request to WebSocket clients
        confirmation_data = {
            "type": "trade_confirmation_required",
            "alert_id": trade_result.get("alert_id"),
            "alert": trade_result.get("alert"),
            "qualified_confidence": trade_result.get("qualified_confidence"),
            "qualification_tags": trade_result.get("qualification_tags"),
            "reason": trade_result.get("reason"),
        }
        await broadcast_json(confirmation_data)
        log_info(
            f"Trade requires confirmation (past last entry time): {trade_result.get('alert_id')}",
            "⚠️",
        )

    elif trade_result.get("action") == "pending":
        trade = trade_result.get("trade", {})

        # Broadcast positions snapshot (includes pending orders)
        await broadcast_positions_snapshot(db_pool, trading_engine)

        # Announce pending order via TTS
        direction = trade.get("direction", "bullish")
        ticker = trade.get("ticker", "SPX")
        limit_price = float(trade.get("limit_price", 0))
        option_type = "call" if direction == "bullish" else "put"
        msg = f"Pending {ticker} {option_type} order at {limit_price:.2f}. Requires approval."
        asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⏳"))
        log_info(f"Pending order created (require approval): {trade_result.get('trade_id')}", "⏳")

    from os import getenv

    DEBUG = getenv("DEBUG", "false").lower() in ("true", "1", "yes")

    if trade_result.get("action") == "opened":
        log_info(f"Trade opened: {trade_result.get('trade_id')}", "🎯")
    elif DEBUG:
        log_debug(f"Trade skipped: {trade_result.get('reason')}")

    return {"status": "ok", "parsed": parsed, "trade": trade_result}
