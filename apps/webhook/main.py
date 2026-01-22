"""
Keryx Webhook Service - Minimal alert receiver for TradingView webhooks.

This service:
1. Receives HTTP POST alerts from TradingView
2. Parses to determine alert type (trade vs level)
3. Publishes to Redis Streams for API consumption
4. Returns 200 OK immediately (TradingView requirement)

NO business logic, NO database access, NO trade decisions.
All processing happens in the API after consuming from Redis.
"""

import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

import redis.asyncio as redis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from shared import get_alert_type, log_error, log_info, log_warning
from alert_parser import extract_source, extract_ticker


def format_alert_for_log(message: str) -> str:
    """
    Format alert message for logging with price formatted as $nnn.nn.

    Examples:
        "MA|MES1!|D50EMA|6902.6671744243" -> "MA|MES1!|D50EMA|$6,902.67"
        "RVW|MNQ1!|Q|25625.4007735949" -> "RVW|MNQ1!|Q|$25,625.40"
    """
    parts = message.split("|")

    if len(parts) < 2:
        return message

    # Format price in the last part if it looks like a number
    last_part = parts[-1]
    formatted_price = _format_price(last_part)
    if formatted_price != last_part:
        parts[-1] = formatted_price

    return "|".join(parts)


def _format_price(price_str: str) -> str:
    """Format a price string as $n,nnn.nn."""
    try:
        price = float(price_str)
        return f"${price:,.2f}"
    except (ValueError, TypeError):
        return price_str


# Configuration
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379")
MAX_MESSAGE_LENGTH = 4000

# Redis stream names
STREAM_TRADE_ALERTS = "alerts:trade"
STREAM_LEVEL_ALERTS = "alerts:level"

# Redis client
redis_client: Optional[redis.Redis] = None


class WebhookPayload(BaseModel):
    """Expected webhook payload structure."""

    message: str


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown lifecycle."""
    global redis_client

    # Startup: Connect to Redis
    try:
        redis_client = redis.from_url(
            REDIS_URL,
            encoding="utf-8",
            decode_responses=True,
        )
        await redis_client.ping()
        log_info(f"Connected to Redis: {REDIS_URL}", "🔗")
    except Exception as e:
        log_error(f"Failed to connect to Redis: {e}")
        redis_client = None

    yield

    # Shutdown: Close Redis
    if redis_client:
        await redis_client.close()
        log_info("Redis connection closed", "🔗")


app = FastAPI(
    title="Keryx Webhook",
    description="Minimal webhook receiver for TradingView alerts",
    lifespan=lifespan,
)


@app.get("/health")
async def health_check():
    """Health check endpoint for container orchestration."""
    redis_ok = False
    if redis_client:
        try:
            await redis_client.ping()
            redis_ok = True
        except Exception:
            pass

    return {
        "status": "healthy" if redis_ok else "degraded",
        "redis": "connected" if redis_ok else "disconnected",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/webhook/alert")
async def receive_alert(request: Request):
    """
    Receive alert from TradingView and publish to Redis.

    CRITICAL: This endpoint must ALWAYS return 200 to TradingView.
    TradingView retries failed webhooks, causing duplicate alerts.
    All errors are logged and swallowed.
    """
    try:
        # Parse request body
        message = None
        raw_body = None

        try:
            raw_body = await request.body()
        except Exception:
            raw_body = b""

        # Try JSON parsing first
        try:
            if raw_body:
                data = json.loads(raw_body)
                if isinstance(data, dict):
                    message = data.get("message", "")
                else:
                    message = str(data)
        except json.JSONDecodeError:
            # Plain text body
            message = raw_body.decode("utf-8") if raw_body else None

        # Validate message
        if not message:
            return {"status": "ok", "action": "ignored", "reason": "empty_message"}

        if len(message) > MAX_MESSAGE_LENGTH:
            log_warning(f"Message exceeds max length ({len(message)} > {MAX_MESSAGE_LENGTH})")
            return JSONResponse(
                status_code=400,
                content={"error": f"Message exceeds maximum length of {MAX_MESSAGE_LENGTH}"},
            )

        # Determine alert type and extract metadata
        alert_type = get_alert_type(message)
        ticker = extract_ticker(message)
        source = extract_source(message)

        # Build alert envelope
        alert_data = {
            "message": message,
            "ticker": ticker,
            "source": source,
            "received_at": datetime.now(timezone.utc).isoformat(),
        }

        # Publish to appropriate Redis stream
        if redis_client:
            try:
                if alert_type == "trade":
                    stream = STREAM_TRADE_ALERTS
                    icon = "📈"  # Trade alert icon
                else:
                    stream = STREAM_LEVEL_ALERTS
                    icon = "📊"  # Level alert icon

                message_id = await redis_client.xadd(
                    stream,
                    {"data": json.dumps(alert_data)},
                )

                # Log with formatted price (skip redundant source/ticker)
                log_info(format_alert_for_log(message), icon)

                return {
                    "status": "ok",
                    "action": "queued",
                    "stream": stream,
                    "message_id": message_id,
                }
            except Exception as e:
                log_error(f"Failed to publish to Redis: {e}")
                # Still return 200 - we don't want TradingView to retry
                return {"status": "ok", "action": "failed", "error": str(e)}
        else:
            log_warning("Redis not connected, alert dropped")
            return {"status": "ok", "action": "dropped", "reason": "redis_disconnected"}

    except Exception as e:
        # NEVER return non-200 to TradingView
        log_error(f"Webhook error: {type(e).__name__}: {e}")
        return {"status": "ok", "error": str(e)}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8001)
