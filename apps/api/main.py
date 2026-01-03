import uvicorn
import asyncio
import json
import io
import numpy as np
import pytz
import struct
import time
import os
import re
import traceback
from datetime import datetime, timedelta, time as dt_time, date
from decimal import Decimal
from typing import Optional
from uuid import UUID, uuid4
import asyncio

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from websockets.server import serve as ws_serve
from websockets import WebSocketServerProtocol
import soundfile as sf
import asyncpg
import yaml
from kokoro_onnx import Kokoro
import onnxruntime as rt

from utils.logger import log_info, log_debug, log_error, log_warning
from utils.notify import notify
from brokers.schwab.auth import router as schwab_router
from brokers.schwab.client import SchwabClient
from routers.settings import router as settings_router, is_approval_required
from routers.trading import router as trading_router
from routers.alerts import router as alerts_router, signals_router
from routers.levels import router as levels_router
from routers.conditions import router as conditions_router
from routers.options import router as options_router
from routers.accounts import router as accounts_router
from routers.system import router as system_router
from routers.positions import router as positions_router
from core.trade_manager import TradeManager
from core.alert_parser import is_level_alert, parse_level_alert, parse_trade_alert, extract_price_from_message
from core.signal_qualifier import SignalQualifier
from core.pnl_calculator import calculate_pnl
from core.exit_checker import check_exit_conditions
from core import backtester
from utils.speech import (
    normalize_for_speech, select_icons, select_voice, process_and_broadcast_alert,
    DEFAULT_VOICE, VOICE_BULLISH, VOICE_BEARISH
)
from utils.broadcaster import (
    add_websocket, remove_websocket, get_websockets, websocket_count,
    broadcast_trade_update, broadcast_position_update, broadcast_price_update,
    broadcast_alert_update, broadcast_error, broadcast_gap_detected,
    broadcast_conditions_update, broadcast_replay_message, broadcast_positions_snapshot
)
from utils.prices import get_current_spx_price, get_spx_open_price

DEBUG = os.getenv("DEBUG", "false").lower() in ("true", "1", "yes")

db_pool: Optional[asyncpg.Pool] = None
trading_engine: Optional[TradeManager] = None

# Cache for SPX opening price (fetched once per day)
spx_open_price_cache: Optional[float] = None
spx_open_price_date: Optional[date] = None
spx_open_price_timestamp: Optional[datetime] = None

# Cache for option quotes (updated every 30s during RTH)
option_quotes_cache: dict = {
    "SPX": {
        "bullish": {"strikes": [], "last_update": None},
        "bearish": {"strikes": [], "last_update": None}
    }
}

# Cache for underlying prices (MES, MNQ, SPX)
# Maps TradingView ticker -> {price, schwab_symbol, last_update}
# NOTE: Futures symbols include month/year and need to be updated on contract roll
# NOTE: Keys must match normalized format (no trailing !) from alert_parser
underlying_prices_cache: dict = {
    "MES1": {"price": None, "schwab_symbol": "/MESH25", "last_update": None},  # March 2025
    "MNQ1": {"price": None, "schwab_symbol": "/NQH25", "last_update": None},  # March 2025 (NQ not MNQ)
    "SPX": {"price": None, "schwab_symbol": "$SPX", "last_update": None}
}

# Ticker mapping: TradingView -> Schwab
# Used to map level tickers to Schwab API symbols
# NOTE: Keys must match normalized format (no trailing !) from alert_parser
TICKER_MAP = {
    "MES1": "/MESH25",  # March 2025 - update on contract roll
    "MNQ1": "/NQH25",   # March 2025 - update on contract roll (NQ not MNQ)
    "SPX": "$SPX",
    "$SPX": "$SPX",
}

# --- Configuration ---
WS_PORT = 8001
WS_HOST = "0.0.0.0"
MODEL_PATH = "./models/kokoro-v1.0.onnx"
VOICES_PATH = "./models/voices-v1.0.bin"
SAMPLE_RATE = 24000



def load_config() -> dict:
    """Load trading configuration from YAML file."""
    config_paths = [
        "/config/trading.yml",
        "./config/trading.yml",
    ]
    for path in config_paths:
        if os.path.exists(path):
            with open(path) as f:
                config = yaml.safe_load(f)
                log_info(f"Loaded config from {path}")
                return config
    log_info("No config file found, using defaults", "⚠️")
    return {"trading": {"enabled": False}}

config = load_config()


def load_voice_config() -> dict:
    """Load voice configuration from YAML file."""
    config_paths = [
        "/config/voice.yml",
        "./config/voice.yml",
    ]
    for path in config_paths:
        if os.path.exists(path):
            with open(path) as f:
                voice_config = yaml.safe_load(f)
                log_info(f"Loaded voice config from {path}")
                return voice_config
    log_info("No voice config file found", "⚠️")
    return {}

voice_config = load_voice_config()


ws_server_task = None
schwab_monitor_task = None
last_schwab_error_time = None

_init_lock = asyncio.Lock()


async def get_db_pool():
    """Lazy database connection - connects on first use."""
    global db_pool, trading_engine, schwab_client, schwab_clients

    if db_pool is not None:
        return db_pool

    async with _init_lock:
        # Double-check after acquiring lock
        if db_pool is not None:
            return db_pool

        database_url = os.environ.get("DATABASE_URL")
        if not database_url:
            return None

        try:
            db_pool = await asyncpg.create_pool(database_url, min_size=1, max_size=5)

            # Initialize Schwab clients for multi-account trading
            from utils.config import TradingConfig
            trading_config = TradingConfig(config.get("trading", {}))

            schwab_clients = {}
            for account in trading_config.accounts.values():
                # Skip pure demo accounts (type == "demo")
                if account.type == "demo":
                    log_info(f"Skipping Schwab client for demo account: {account.name}")
                    continue

                try:
                    # Initialize Schwab client for pricing (and optionally trading if account_hash set)
                    schwab_clients[account.name] = SchwabClient(
                        token_path="/app/data/schwab_tokens.json",
                        account_hash=account.account_hash  # None = pricing only, set = can place orders
                    )
                    if account.account_hash:
                        log_info(f"Initialized Schwab client for account: {account.name} (pricing + trading)")
                    else:
                        log_info(f"Initialized Schwab client for account: {account.name} (pricing only)")
                except Exception as e:
                    log_error(f"Failed to initialize Schwab client for {account.name}: {e}")

            # Keep backward compatibility: set schwab_client to first non-demo client
            schwab_client = next(iter(schwab_clients.values()), None)

            # Initialize trade manager with all Schwab clients
            engine_config = {**config.get("trading", {}), "signal_qualification": config.get("signal_qualification", {})}
            trading_engine = TradeManager(db_pool, engine_config, schwab_clients)

            # Store in app.state for dependency injection in routers
            app.state.db_pool = db_pool
            app.state.trading_engine = trading_engine
            app.state.config = config
            app.state.schwab_client = schwab_client
            app.state.schwab_clients = schwab_clients

            log_info("Database connected, trade manager initialized with multi-account support")
            return db_pool
        except Exception as e:
            log_error(f"Database connection failed: {e}")
            return None


# --- Global State ---
app = FastAPI()

# CORS middleware for development (web on port 5173)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Catch unhandled exceptions and notify."""
    error_msg = f"{type(exc).__name__}: {str(exc)[:100]}"
    log_error(f"Unhandled exception on {request.url.path}: {error_msg}")

    # Notify via TTS (but not for every little thing)
    critical_paths = ["/webhook/alert", "/eod", "/trades"]
    if any(request.url.path.startswith(p) for p in critical_paths):
        notify(f"Server error: {type(exc).__name__}")

    return JSONResponse(
        status_code=500,
        content={"error": error_msg, "path": request.url.path}
    )

kokoro_tts: Kokoro = None


# --- WebSocket Handling ---
async def audio_websocket_handler(websocket: WebSocketServerProtocol):
    """Handles new WebSocket connections."""
    add_websocket(websocket)
    log_debug(f"Client connected: {websocket.remote_address}")
    try:
        await websocket.wait_closed()
    finally:
        remove_websocket(websocket)
        log_debug(f"Client disconnected: {websocket.remote_address}")




def get_cached_price(ticker: str) -> Optional[float]:
    """
    Get the cached price for a ticker.

    Handles ticker mapping (e.g., "MES1" -> "MES1!") and returns
    the most recent polled price from the cache.

    Args:
        ticker: Ticker symbol (e.g., "MES1!", "MES1", "SPX")

    Returns:
        Current price or None if not available
    """
    # Normalize ticker (handle variations like MES1 vs MES1!)
    normalized = ticker
    if ticker in TICKER_MAP:
        # Map to canonical form used in cache
        for cache_ticker in underlying_prices_cache.keys():
            if TICKER_MAP.get(ticker) == TICKER_MAP.get(cache_ticker):
                normalized = cache_ticker
                break

    # Get from cache
    if normalized in underlying_prices_cache:
        return underlying_prices_cache[normalized]["price"]

    return None


async def load_latest_prices_from_db():
    """
    Load the latest prices from the database into the in-memory cache.
    Called on startup and can be called manually to refresh.
    """
    global underlying_prices_cache, spx_open_price_cache, spx_open_price_date, spx_open_price_timestamp

    if not db_pool:
        await get_db_pool()

    if not db_pool:
        log_warning("Cannot load prices: database not available")
        return

    try:
        # Get latest price for each ticker
        for ticker in underlying_prices_cache.keys():
            # Get most recent price for this ticker from any source
            row = await db_pool.fetchrow("""
                SELECT price, source, timestamp
                FROM underlying_prices
                WHERE ticker = $1
                ORDER BY timestamp DESC
                LIMIT 1
            """, ticker)

            if row:
                underlying_prices_cache[ticker]["price"] = float(row["price"])
                underlying_prices_cache[ticker]["last_update"] = row["timestamp"]
                log_info(f"Loaded price from DB: {ticker} = ${row['price']:.2f} (source: {row['source']})")

        # Load SPX reference price from TV-CAG (prev close) or TV-OAG (legacy) source (only if from today)
        today = datetime.now().date()
        ref_row = await db_pool.fetchrow("""
            SELECT price, timestamp, source
            FROM underlying_prices
            WHERE ticker = 'SPX' AND source IN ('TV-CAG', 'TV-OAG')
                AND DATE(timestamp) = $1
            ORDER BY timestamp DESC
            LIMIT 1
        """, today)

        if ref_row:
            spx_open_price_cache = float(ref_row["price"])
            spx_open_price_date = ref_row["timestamp"].date()
            spx_open_price_timestamp = ref_row["timestamp"]
            log_info(f"Loaded SPX reference price cache: ${spx_open_price_cache:.2f} from {ref_row['source']}")

    except Exception as e:
        log_error(f"Error loading prices from database: {e}")


# --- TradingView Webhook Endpoint ---
@app.post("/webhook/alert", tags=["Webhooks"])
async def receive_tradingview_alert(request: Request):
    """Receives the HTTP POST request from TradingView."""
    try:
        payload = await request.json()
    except json.JSONDecodeError:
        payload = {"message": (await request.body()).decode("utf-8")}

    message = payload.get("message", "")
    if not message:
        return {"status": "error", "message": "No message provided"}

    # Route based on message type
    if is_level_alert(message):
        return await handle_level_alert(message)
    else:
        return await handle_trade_alert(message, payload)


# --- Announcement Endpoint (no database storage) ---
@app.post("/tts/announce", tags=["Webhooks"])
async def announce(request: Request):
    """
    TTS announcement endpoint for internal notifications.
    Does NOT store to database - use for scheduled announcements, status updates, etc.
    """
    try:
        payload = await request.json()
    except json.JSONDecodeError:
        payload = {"message": (await request.body()).decode("utf-8")}

    message = payload.get("message", "")
    if not message:
        return {"status": "error", "message": "No message provided"}

    voice = payload.get("voice", DEFAULT_VOICE)
    icons = payload.get("icons", ICON_INFO)

    log_info(f"Announcement: {message}", icons)

    # Broadcast TTS without storing to database
    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, message, voice, icons))

    return {"status": "ok", "action": "announced"}


"""
Updated handle_level_alert() for main.py

Replace the existing handle_level_alert function with this version.
It adds handlers for:
- "level" type (MA, RVW, DVW single-level updates)
- "price" type (SPX price updates for trade management)
- "zone" type (FVG zones)
"""


async def handle_level_alert(message: str) -> dict:
    """Handle level alert (levels, zones, prices) - no TTS."""
    global spx_open_price_cache, spx_open_price_date, spx_open_price_timestamp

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
        log_debug(f"Level Received: {ticker} | {parsed.get('display_name', parsed['name'])} @ {parsed['price']}", "📊")
    elif alert_type == "levels":
        count = len(parsed.get('levels', {}))
        log_debug(f"Level Received: {ticker} | {count} from {source}", "📊")
    elif alert_type == "zone":
        zone_type = parsed.get('zone_type', 'unknown')
        log_debug(f"Level Received: {ticker} | {zone_type} {parsed.get('bottom_price')} - {parsed.get('top_price')}", "📊")
    # Handle active zone updates (FVGACTIVE)
    if parsed["type"] == "zones":
        zones = parsed.get("zones", [])
        stored = 0
        for zone in zones:
            await trading_engine.store_zone(
                ticker,
                zone["zone_type"],
                zone["top_price"],
                zone["bottom_price"],
                source,
                message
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
        await db_pool.execute("""
            UPDATE zones
            SET invalidated_at = NOW()
            WHERE ticker = $1
              AND name = $2
              AND top_price = $3
              AND bottom_price = $4
              AND invalidated_at IS NULL
        """, ticker, zone_type, top_price, bottom_price)

        log_info(f"Zone Filled: {ticker} | {zone_type} {bottom_price} - {top_price}", "✓")
        return {"status": "ok", "type": "zone_fill", "zone_type": zone_type}

    else:
        log_debug(f"Level Received: {alert_type.upper()} from {source} | {ticker}", "📊")

    await get_db_pool()

    if not trading_engine:
        return {"status": "ok", "type": "data", "trading": "disabled"}

    # Handle market conditions (from conditions-0dte indicator)
    if parsed["type"] == "market_conditions":
        try:
            await db_pool.execute("""
                INSERT INTO market_conditions
                (ticker, opinion_score, overextension, momentum_state, volatility_percentile, price_deviation,
                 volume_surge, price_structure, time_multiplier, session_progress, source)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            """,
                ticker,
                parsed['opinion_score'],
                parsed['overextension'],
                parsed['momentum_state'],
                parsed['volatility_percentile'],
                parsed['price_deviation'],
                parsed.get('volume_surge'),
                parsed.get('price_structure'),
                parsed.get('time_multiplier'),
                parsed.get('session_progress'),
                parsed['source']
            )

            log_debug(f"Conditions Received: {ticker} | Opinion: {parsed['opinion_score']} | Mom: {parsed['momentum_state']} | Vol: {parsed['volatility_percentile']}%ile", "📊")

            # Broadcast via WebSocket
            conditions_data = {
                "ticker": ticker,
                "opinion_score": parsed['opinion_score'],
                "overextension": parsed['overextension'],
                "momentum_state": parsed['momentum_state'],
                "volatility_percentile": parsed['volatility_percentile'],
                "price_deviation": parsed['price_deviation'],
                "volume_surge": parsed.get('volume_surge'),
                "price_structure": parsed.get('price_structure'),
                "time_multiplier": parsed.get('time_multiplier'),
                "session_progress": parsed.get('session_progress'),
                "timestamp": datetime.now().isoformat()
            }
            asyncio.create_task(broadcast_conditions_update(conditions_data))

            return {"status": "ok", "type": "market_conditions", "ticker": ticker, "opinion": parsed['opinion_score']}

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
                    "created_at": datetime.now().isoformat()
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
        await db_pool.execute("""
            INSERT INTO underlying_prices (timestamp, ticker, price, timeframe, source)
            VALUES (NOW(), $1, $2, $3, $4)
            ON CONFLICT (ticker, timestamp, source) DO NOTHING
        """, ticker, open_price, None, "TV-OAG")

        # Update in-memory caches
        if ticker == "SPX":
            spx_open_price_cache = open_price
            spx_open_price_date = datetime.now().date()
            spx_open_price_timestamp = datetime.now(pytz.UTC)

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
            underlying_prices_cache[ticker]["last_update"] = datetime.now()

            # Store in database
            await db_pool.execute("""
                INSERT INTO underlying_prices (timestamp, ticker, price, timeframe, source)
                VALUES (NOW(), $1, $2, $3, $4)
            """, ticker, price, timeframe or None, "TV-PRICE")

            # Broadcast to WebSocket clients
            await broadcast_price_update(ticker, price)

            # Log price update
            tf_str = f" {timeframe}" if timeframe else ""
            log_info(f"Price update: {ticker}{tf_str} ${price:.2f} TV-PRICE")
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

    # Handle conditions updates (reversal setups)
    if parsed["type"] == "conditions":
        setup_direction = parsed.get("setup_direction")
        score = parsed.get("score")
        quality = parsed.get("quality")
        momentum_state = parsed.get("momentum_state")
        extension_state = parsed.get("extension_state")
        adx_exhausted = parsed.get("adx_exhausted", False)
        is_choppy = parsed.get("is_choppy", False)
        atr_percentile = parsed.get("atr_percentile")

        await get_db_pool()
        await db_pool.execute("""
            INSERT INTO conditions (ticker, setup_direction, score, quality, momentum_state, extension_state, adx_exhausted, is_choppy, atr_percentile, raw_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        """, ticker, setup_direction, Decimal(str(score)), quality, momentum_state, extension_state, adx_exhausted, is_choppy, atr_percentile, message)

        log_info(f"Conditions: {ticker} | {setup_direction} {quality} (score: {score})", "🎯")
        return {"status": "ok", "type": "conditions", "setup": setup_direction, "quality": quality}

    return {"status": "ok", "type": parsed["type"]}


def format_alert_for_voice(parsed: dict) -> str:
    """
    Convert parsed pipe-delimited alert to voice-friendly message.

    Example: REV|SPX|bearish|Consolidation Breakdown (65%)|6888
    Becomes: "SPX bearish consolidation breakdown at 6888, 65 percent confidence"
    """
    ticker = parsed.get("ticker", "")
    direction = parsed.get("direction", "")
    signal_msg = parsed.get("signal_type", "").replace("_", " ")
    confidence = parsed.get("confidence")
    price = parsed.get("price")

    # Build voice message
    parts = []
    if ticker:
        parts.append(ticker)
    if direction:
        parts.append(direction)
    if signal_msg:
        parts.append(signal_msg)

    message = " ".join(parts)

    # Add price
    if price:
        message += f" at {int(price)}"

    # Add confidence
    if confidence:
        message += f", {confidence} percent confidence"

    return message


async def handle_trade_alert(message: str, payload: dict) -> dict:
    """Handle trade alert - TTS + potential trade."""
    # Parse trade alert
    parsed = parse_trade_alert(message)

    # Override with payload values if present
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

    if not parsed.get("price"):
        parsed["price"] = extract_price_from_message(message)

    requested_voice = payload.get("voice")
    voice = select_voice(message, requested_voice)
    icons = select_icons(message)

    log_info(f"Alert Received: {message}", icons)

    # Broadcast TTS
    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, message, voice, icons))

    # Process for trading
    trade_result = {"action": "skipped", "reason": "trading disabled or missing data"}

    await get_db_pool()

    # Always store the alert to database, even if it can't trigger a trade
    # Use 'or' to handle None values, not just missing keys
    # Strip "!" from ticker for consistent storage
    ticker = (parsed.get("ticker") or "SPX").replace("!", "")

    alert = {
        "ticker": ticker,
        "source": parsed.get("source"),
        "message": message,
        "direction": parsed.get("direction"),
        "confidence": parsed.get("confidence") or 0,  # Default to 0 if None (informational alerts)
        "price": parsed.get("price"),
        "alert_type": "signal",
        "icons": icons,
        "timestamp": parsed.get("timestamp")  # Custom timestamp for manual/historical alerts
    }

    # Store alert if trading engine is available
    alert_id = None
    if trading_engine:
        try:
            # Only process as trade signal if it has confidence (i.e., reversal signals)
            # Informational alerts (Golden Cross, etc.) have no confidence and are stored to level_alerts
            if parsed.get("direction") and parsed.get("price") and parsed.get("confidence") is not None:
                trade_result = await trading_engine.process_signal(alert, require_approval=is_approval_required())
                alert_id = trade_result.get("alert_id")
            else:
                # Check if source is identifiable
                source = parsed.get("source")
                if not source:
                    # Log but don't store alerts with unknown source (likely manual TV alerts)
                    log_info(f"Skipping storage for alert with unknown source: {message}", "ℹ️")
                    trade_result = {"action": "skipped", "reason": "unknown source (not stored)"}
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
                        words = [w for w in msg_lower.split() if len(w) > 3 and w not in ['the', 'and', 'for', 'with']]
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
                        message=message,
                        icons=icons
                    )
                    trade_result = {"action": "stored", "reason": "informational alert (level_alerts)", "alert_id": str(alert_id)}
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
            "reason": trade_result.get("reason")
        }
        await broadcast_json(confirmation_data)
        log_info(f"Trade requires confirmation (past last entry time): {trade_result.get('alert_id')}", "⚠️")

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

    if trade_result.get("action") == "opened":
        log_info(f"Trade opened: {trade_result.get('trade_id')}", "🎯")
    elif DEBUG:
        log_debug(f"Trade skipped: {trade_result.get('reason')}")

    return {"status": "ok", "parsed": parsed, "trade": trade_result}

async def schwab_auth_monitor():
    """Monitor Schwab authentication and alert if failed."""
    global last_schwab_error_time

    while True:
        try:
            await asyncio.sleep(60)  # Check every 1 minute

            if not trading_engine or not trading_engine.schwab_clients:
                continue

            # Try to check if client is working
            try:
                # Test the token by checking if it's valid
                from schwab_auth import load_tokens
                tokens = load_tokens()

                if not tokens:
                    # Send voice alert - no tokens found
                    current_time = datetime.utcnow()
                    if last_schwab_error_time is None or (current_time - last_schwab_error_time).total_seconds() > 55:
                        msg = "Warning: Schwab authentication token is missing. Please re-authenticate to continue trading."
                        voice = select_voice(msg)
                        asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⚠️"))
                        last_schwab_error_time = current_time
                        log_warning("Schwab auth missing - voice alert sent")
                else:
                    # Check if token is expired
                    expires_at = tokens.get("expires_at")
                    if expires_at:
                        from datetime import datetime as dt
                        exp_time = dt.fromisoformat(expires_at)
                        if dt.now() > exp_time:
                            # Token expired - send alert
                            current_time = datetime.utcnow()
                            if last_schwab_error_time is None or (current_time - last_schwab_error_time).total_seconds() > 55:
                                msg = "Warning: Schwab authentication token has expired. Please re-authenticate to continue trading."
                                voice = select_voice(msg)
                                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⚠️"))
                                last_schwab_error_time = current_time
                                log_warning("Schwab token expired - voice alert sent")

            except Exception as e:
                current_time = datetime.utcnow()
                if last_schwab_error_time is None or (current_time - last_schwab_error_time).total_seconds() > 55:
                    msg = "Warning: Schwab authentication has failed. Please re-authenticate to continue trading."
                    voice = select_voice(msg)
                    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⚠️"))
                    last_schwab_error_time = current_time
                    log_warning(f"Schwab auth check failed: {e}")

        except Exception as e:
            log_error(f"Schwab monitor error: {e}")

app.include_router(schwab_router)
app.include_router(settings_router)
app.include_router(trading_router)
app.include_router(alerts_router)
app.include_router(signals_router)
app.include_router(levels_router)
app.include_router(conditions_router)
app.include_router(options_router)
app.include_router(accounts_router)
app.include_router(system_router)
app.include_router(positions_router)
schwab_client: SchwabClient = None
schwab_clients: dict = {}  # Dictionary of account_name -> SchwabClient

@app.on_event("startup")
async def startup_event():
    """Start background tasks on startup."""
    global kokoro_tts, schwab_monitor_task, ws_server_task, schwab_client, schwab_clients

    log_debug("startup_event starting")

    # Load TTS model
    log_debug("Loading Kokoro model...")
    try:
        session = rt.InferenceSession(MODEL_PATH, providers=['CPUExecutionProvider'])
        kokoro_tts = Kokoro.from_session(session, VOICES_PATH)
        log_debug("Kokoro loaded successfully")
    except Exception as e:
        log_error(f"Kokoro failed: {e}")
        traceback.print_exc()
        kokoro_tts = None

    # Store in app.state for dependency injection
    app.state.kokoro_tts = kokoro_tts
    app.state.option_quotes_cache = option_quotes_cache
    app.state.schwab_clients = schwab_clients

    # Start WebSocket server
    log_debug(f"Starting WebSocket server on port {WS_PORT}")

    async def run_ws_server():
        try:
            async with ws_serve(audio_websocket_handler, WS_HOST, WS_PORT):
                log_info(f"WebSocket server running on {WS_HOST}:{WS_PORT}")
                await asyncio.Future()
        except Exception as e:
            log_error(f"WebSocket server failed: {e}")
            traceback.print_exc()

    ws_server_task = asyncio.create_task(run_ws_server())

    # Start Schwab auth monitor
    schwab_monitor_task = asyncio.create_task(schwab_auth_monitor())
    log_info("Schwab auth monitor started", "🔐")

    # Load latest prices from database into cache
    asyncio.create_task(load_latest_prices_from_db())

    # Start schedulers
    asyncio.create_task(price_polling_scheduler())
    asyncio.create_task(option_quotes_scheduler())
    asyncio.create_task(time_decay_warning_scheduler())
    asyncio.create_task(positions_update_scheduler())
    asyncio.create_task(trade_monitor_scheduler())
    asyncio.create_task(announcement_scheduler())

    log_debug("startup_event complete")


@app.patch("/trades/{trade_id}/pending", tags=["Trading"])
async def update_pending_trade(trade_id: str, request: Request):
    """Update a pending limit order."""
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid tradeId format"}

    # Fetch the trade
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "pending":
        return {"error": "Trade is not pending", "status": trade["status"]}

    # Parse request body
    data = await request.json()

    # Build update query dynamically
    updates = []
    params = []
    param_idx = 1

    if "direction" in data:
        updates.append(f"direction = ${param_idx}")
        params.append(data["direction"])
        param_idx += 1
        # Also update option_type based on direction
        option_type = "call" if data["direction"] == "bullish" else "put"
        updates.append(f"option_type = ${param_idx}")
        params.append(option_type)
        param_idx += 1

    if "limit_price" in data:
        updates.append(f"limit_price = ${param_idx}")
        params.append(Decimal(str(data["limit_price"])))
        param_idx += 1
        # Also update entry_price for pending orders
        updates.append(f"entry_price = ${param_idx}")
        params.append(Decimal(str(data["limit_price"])))
        param_idx += 1

    if "spx_stop_loss" in data:
        updates.append(f"spx_stop_loss = ${param_idx}")
        params.append(Decimal(str(data["spx_stop_loss"])) if data["spx_stop_loss"] else None)
        param_idx += 1

    if "spx_profit_target" in data:
        updates.append(f"spx_profit_target = ${param_idx}")
        params.append(Decimal(str(data["spx_profit_target"])) if data["spx_profit_target"] else None)
        param_idx += 1

    if "spx_breakeven_price" in data:
        updates.append(f"spx_breakeven_price = ${param_idx}")
        params.append(Decimal(str(data["spx_breakeven_price"])) if data["spx_breakeven_price"] else None)
        param_idx += 1

    if not updates:
        return {"error": "No updates provided"}

    # Add trade_id as final param
    params.append(trade_uuid)

    query = f"""
        UPDATE trades
        SET {', '.join(updates)}
        WHERE id = ${param_idx}
        RETURNING *
    """

    updated_trade = await db_pool.fetchrow(query, *params)

    log_info(f"✏️ Updated pending order: limit=${float(updated_trade['limit_price']):.2f}")

    # Broadcast positions update
    await broadcast_positions_snapshot(db_pool, trading_engine)

    return {"status": "ok", "trade": dict(updated_trade)}


@app.get("/alerts/{alert_id}/flowchart", tags=["Alerts"])
async def get_alert_flowchart(alert_id: str, format: str = "json"):
    """
    Get signal qualification flowchart for an alert.

    Args:
        alert_id: UUID of the alert
        format: Output format - "json" (default) or "mermaid"

    Returns:
        Flowchart data in requested format
    """
    await get_db_pool()

    try:
        alert_uuid = UUID(alert_id)
    except ValueError:
        return {"error": "Invalid alert_id format"}

    # Fetch confidence record and alert data by alert_id
    row = await db_pool.fetchrow("""
        SELECT
            c.*,
            a.ticker,
            a.direction,
            a.message,
            a.price,
            a.created_at as timestamp
        FROM confidences c
        JOIN trade_alerts a ON c.alert_id = a.id
        WHERE a.id = $1
    """, alert_uuid)

    if not row:
        return {"error": "No confidence record found for this alert"}

    trace = row["qualification_trace"]

    # Parse JSON string if needed
    if isinstance(trace, str):
        trace = json.loads(trace)

    # If trace is missing, regenerate it from historical data
    if not trace:
        log_info(f"Regenerating qualification trace for alert {alert_id}")

        from signal_qualifier import (
            get_levels_at_timestamp,
            get_fvg_zones_at_timestamp,
            get_market_conditions_at_timestamp,
            map_ticker_for_levels
        )

        # Fetch historical data at the alert's timestamp
        ticker = row["ticker"]
        timestamp = row["timestamp"]
        direction = row["direction"]
        price = float(row["price"]) if row["price"] else 0
        raw_confidence = row["raw_score"]

        levels = await get_levels_at_timestamp(db_pool, ticker, timestamp)
        fvg_zones = await get_fvg_zones_at_timestamp(db_pool, ticker, timestamp)
        market_conditions = await get_market_conditions_at_timestamp(db_pool, ticker, timestamp)
        level_ticker = map_ticker_for_levels(ticker)

        # Get signal qualifier instance (should be available globally)
        if not trading_engine:
            return {"error": "Cannot regenerate trace: trading engine not initialized"}

        # Re-run qualification
        qualification_result = trading_engine.qualifier.process(
            signal={
                "direction": direction,
                "confidence": raw_confidence,
                "price": price
            },
            levels=levels,
            current_price=price,
            fvg_zones=fvg_zones,
            market_conditions=market_conditions,
            level_ticker=level_ticker,
            get_price_func=lambda t: get_cached_price(t)
        )

        trace = qualification_result.flowchart_trace

        if not trace:
            return {"error": "Failed to regenerate flowchart trace"}

        # Optionally save regenerated trace back to database
        await db_pool.execute("""
            UPDATE confidences
            SET qualification_trace = $1
            WHERE alert_id = $2
        """, json.dumps(trace), alert_uuid)

        log_info(f"Successfully regenerated and saved trace for alert {alert_id}")

    if format == "mermaid":
        # Generate Mermaid flowchart from trace
        from flowchart_builder import FlowchartBuilder

        # Create builder and reconstruct (we'll use the stored trace to generate Mermaid)
        # For now, let's generate Mermaid directly from the trace data
        nodes = trace.get("nodes", [])
        path = trace.get("path", [])
        metadata = trace.get("metadata", {})

        mermaid_lines = ["flowchart TD"]

        # Add node definitions
        for node in nodes:
            node_id = node["id"]
            # Replace newlines with <br/> and escape quotes for Mermaid
            label = (node["label"]
                .replace('\\n', '<br/>')  # Replace literal \n strings first
                .replace('\n', '<br/>')   # Replace actual newline characters
                .replace('"', '#quot;')   # Escape quotes for Mermaid
            )

            # Choose node shape based on type - wrap labels in quotes for proper escaping
            if node["type"] == "start" or node["type"] == "end":
                shape = f'(["{label}"])'
            elif node["type"] == "decision":
                shape = f'{{{{"{label}"}}}}'
            elif node["type"] == "blocker":
                shape = f'[/"{label}"/]'
            else:  # process
                shape = f'["{label}"]'

            mermaid_lines.append(f"    {node_id}{shape}")

        # Add edges
        for i in range(len(path) - 1):
            current_id = path[i]
            next_id = path[i + 1]
            mermaid_lines.append(f"    {current_id} --> {next_id}")

        # Add styling based on adjustment (upgrade/downgrade/neutral)
        mermaid_lines.append("")
        mermaid_lines.append("    classDef startBullish fill:#fff,stroke:#4caf50,stroke-width:3px,color:#4caf50")
        mermaid_lines.append("    classDef startBearish fill:#fff,stroke:#e53935,stroke-width:3px,color:#e53935")
        mermaid_lines.append("    classDef endUpgrade fill:#c8e6c9,stroke:#4caf50,stroke-width:3px,color:#000")
        mermaid_lines.append("    classDef endDowngrade fill:#ffcdd2,stroke:#e53935,stroke-width:3px,color:#000")
        mermaid_lines.append("    classDef endNeutral fill:#fff,stroke:#666,stroke-width:3px,color:#000")
        mermaid_lines.append("    classDef upgrade fill:#c8e6c9,stroke:#4caf50,stroke-width:2px,color:#000")
        mermaid_lines.append("    classDef downgrade fill:#ffcdd2,stroke:#e53935,stroke-width:2px,color:#000")
        mermaid_lines.append("    classDef neutral fill:#bbdefb,stroke:#1976d2,stroke-width:2px,color:#000")
        mermaid_lines.append("    classDef blocker fill:#ffebee,stroke:#f44336,stroke-width:3px,color:#000")

        # Apply classes based on node type and adjustment
        for node in nodes:
            if node["type"] == "start":
                # Color start node based on signal direction
                direction = metadata.get("signal_direction", "").lower()
                if direction == "bullish":
                    mermaid_lines.append(f"    class {node['id']} startBullish")
                else:
                    mermaid_lines.append(f"    class {node['id']} startBearish")
            elif node["type"] == "end":
                # Color end node based on total adjustment
                total_adj = metadata.get("total_adjustment", 0)
                if total_adj > 0:
                    mermaid_lines.append(f"    class {node['id']} endUpgrade")
                elif total_adj < 0:
                    mermaid_lines.append(f"    class {node['id']} endDowngrade")
                else:
                    mermaid_lines.append(f"    class {node['id']} endNeutral")
            elif node["type"] == "blocker":
                mermaid_lines.append(f"    class {node['id']} blocker")
            else:
                # Color by adjustment: green for upgrade, red for downgrade, blue for neutral
                adjustment = node.get("metadata", {}).get("adjustment", 0)
                if adjustment > 0:
                    mermaid_lines.append(f"    class {node['id']} upgrade")
                elif adjustment < 0:
                    mermaid_lines.append(f"    class {node['id']} downgrade")
                else:
                    mermaid_lines.append(f"    class {node['id']} neutral")

        return {
            "format": "mermaid",
            "flowchart": "\n".join(mermaid_lines),
            "metadata": metadata
        }
    else:
        # Return JSON format
        return {
            "format": "json",
            "alert_id": alert_id,
            "ticker": row["ticker"],
            "direction": row["direction"],
            "raw_score": row["raw_score"],
            "qualified_score": row["qualified_score"],
            "flowchart": trace,
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None
        }


@app.get("/confidences/{confidence_id}/flowchart", tags=["Trading"])
async def get_confidence_flowchart(confidence_id: str, format: str = "json"):
    """
    Get signal qualification flowchart for a confidence record.

    Args:
        confidence_id: UUID of the confidence record
        format: Output format - "json" (default) or "mermaid"

    Returns:
        Flowchart data in requested format
    """
    await get_db_pool()

    try:
        confidence_uuid = UUID(confidence_id)
    except ValueError:
        return {"error": "Invalid confidence_id format"}

    # Fetch confidence record with flowchart trace
    row = await db_pool.fetchrow("""
        SELECT
            c.*,
            a.ticker,
            a.direction,
            a.message,
            a.price,
            a.created_at as timestamp
        FROM confidences c
        JOIN trade_alerts a ON c.alert_id = a.id
        WHERE c.id = $1
    """, confidence_uuid)

    if not row:
        return {"error": "Confidence record not found"}

    trace = row["qualification_trace"]

    # Parse JSON string if needed
    if isinstance(trace, str):
        trace = json.loads(trace)

    # If trace is missing, regenerate it from historical data
    if not trace:
        log_info(f"Regenerating qualification trace for confidence {confidence_id}")

        from signal_qualifier import (
            get_levels_at_timestamp,
            get_fvg_zones_at_timestamp,
            get_market_conditions_at_timestamp,
            map_ticker_for_levels
        )

        # Fetch historical data at the alert's timestamp
        ticker = row["ticker"]
        timestamp = row["timestamp"]
        direction = row["direction"]
        price = float(row["price"]) if row["price"] else 0
        raw_confidence = row["raw_score"]

        levels = await get_levels_at_timestamp(db_pool, ticker, timestamp)
        fvg_zones = await get_fvg_zones_at_timestamp(db_pool, ticker, timestamp)
        market_conditions = await get_market_conditions_at_timestamp(db_pool, ticker, timestamp)
        level_ticker = map_ticker_for_levels(ticker)

        # Get signal qualifier instance
        if not trading_engine:
            return {"error": "Cannot regenerate trace: trading engine not initialized"}

        # Re-run qualification
        qualification_result = trading_engine.qualifier.process(
            signal={
                "direction": direction,
                "confidence": raw_confidence,
                "price": price
            },
            levels=levels,
            current_price=price,
            fvg_zones=fvg_zones,
            market_conditions=market_conditions,
            level_ticker=level_ticker,
            get_price_func=lambda t: get_cached_price(t)
        )

        trace = qualification_result.flowchart_trace

        if not trace:
            return {"error": "Failed to regenerate flowchart trace"}

        # Save regenerated trace back to database
        await db_pool.execute("""
            UPDATE confidences
            SET qualification_trace = $1
            WHERE id = $2
        """, json.dumps(trace), confidence_uuid)

        log_info(f"Successfully regenerated and saved trace for confidence {confidence_id}")

    if format == "mermaid":
        # Generate Mermaid flowchart from trace
        from flowchart_builder import FlowchartBuilder

        # Create builder and reconstruct (we'll use the stored trace to generate Mermaid)
        # For now, let's generate Mermaid directly from the trace data
        nodes = trace.get("nodes", [])
        path = trace.get("path", [])
        metadata = trace.get("metadata", {})

        mermaid_lines = ["flowchart TD"]

        # Add node definitions
        for node in nodes:
            node_id = node["id"]
            # Replace newlines with <br/> and escape quotes for Mermaid
            label = (node["label"]
                .replace('\\n', '<br/>')  # Replace literal \n strings first
                .replace('\n', '<br/>')   # Replace actual newline characters
                .replace('"', '#quot;')   # Escape quotes for Mermaid
            )

            # Choose node shape based on type - wrap labels in quotes for proper escaping
            if node["type"] == "start" or node["type"] == "end":
                shape = f'(["{label}"])'
            elif node["type"] == "decision":
                shape = f'{{{{"{label}"}}}}'
            elif node["type"] == "blocker":
                shape = f'[/"{label}"/]'
            else:  # process
                shape = f'["{label}"]'

            mermaid_lines.append(f"    {node_id}{shape}")

        # Add edges
        for i in range(len(path) - 1):
            current_id = path[i]
            next_id = path[i + 1]
            mermaid_lines.append(f"    {current_id} --> {next_id}")

        # Add styling based on adjustment (upgrade/downgrade/neutral)
        mermaid_lines.append("")
        mermaid_lines.append("    classDef startBullish fill:#fff,stroke:#4caf50,stroke-width:3px,color:#4caf50")
        mermaid_lines.append("    classDef startBearish fill:#fff,stroke:#e53935,stroke-width:3px,color:#e53935")
        mermaid_lines.append("    classDef endUpgrade fill:#c8e6c9,stroke:#4caf50,stroke-width:3px,color:#000")
        mermaid_lines.append("    classDef endDowngrade fill:#ffcdd2,stroke:#e53935,stroke-width:3px,color:#000")
        mermaid_lines.append("    classDef endNeutral fill:#fff,stroke:#666,stroke-width:3px,color:#000")
        mermaid_lines.append("    classDef upgrade fill:#c8e6c9,stroke:#4caf50,stroke-width:2px,color:#000")
        mermaid_lines.append("    classDef downgrade fill:#ffcdd2,stroke:#e53935,stroke-width:2px,color:#000")
        mermaid_lines.append("    classDef neutral fill:#bbdefb,stroke:#1976d2,stroke-width:2px,color:#000")
        mermaid_lines.append("    classDef blocker fill:#ffebee,stroke:#f44336,stroke-width:3px,color:#000")

        # Apply classes based on node type and adjustment
        for node in nodes:
            if node["type"] == "start":
                # Color start node based on signal direction
                direction = metadata.get("signal_direction", "").lower()
                if direction == "bullish":
                    mermaid_lines.append(f"    class {node['id']} startBullish")
                else:
                    mermaid_lines.append(f"    class {node['id']} startBearish")
            elif node["type"] == "end":
                # Color end node based on total adjustment
                total_adj = metadata.get("total_adjustment", 0)
                if total_adj > 0:
                    mermaid_lines.append(f"    class {node['id']} endUpgrade")
                elif total_adj < 0:
                    mermaid_lines.append(f"    class {node['id']} endDowngrade")
                else:
                    mermaid_lines.append(f"    class {node['id']} endNeutral")
            elif node["type"] == "blocker":
                mermaid_lines.append(f"    class {node['id']} blocker")
            else:
                # Color by adjustment: green for upgrade, red for downgrade, blue for neutral
                adjustment = node.get("metadata", {}).get("adjustment", 0)
                if adjustment > 0:
                    mermaid_lines.append(f"    class {node['id']} upgrade")
                elif adjustment < 0:
                    mermaid_lines.append(f"    class {node['id']} downgrade")
                else:
                    mermaid_lines.append(f"    class {node['id']} neutral")

        return {
            "format": "mermaid",
            "flowchart": "\n".join(mermaid_lines),
            "metadata": metadata
        }
    else:
        # Return JSON format
        return {
            "format": "json",
            "confidence_id": confidence_id,
            "ticker": row["ticker"],
            "direction": row["direction"],
            "raw_score": row["raw_score"],
            "qualified_score": row["qualified_score"],
            "flowchart": trace,
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None
        }


@app.post("/trades/from-alert/{alert_id}", tags=["Trading"])
async def open_trade_from_alert(alert_id: str):
    """
    Manually trigger a trade from an existing alert.
    Bypasses confidence threshold and max trades check.
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        alert_uuid = UUID(alert_id)
    except ValueError:
        return {"error": "Invalid alert_id format"}

    # Fetch the alert
    alert = await db_pool.fetchrow(
        "SELECT * FROM alerts WHERE id = $1",
        alert_uuid
    )

    if not alert:
        return {"error": "Alert not found"}

    if not alert["direction"]:
        return {"error": "Alert has no direction (not a signal alert)"}

    if not alert["price"]:
        return {"error": "Alert has no price"}

    # Check if trade already exists for this alert
    existing = await db_pool.fetchrow(
        "SELECT id FROM trades WHERE alert_id = $1",
        alert_uuid
    )

    if existing:
        return {"error": "Trade already exists for this alert", "trade_id": str(existing["id"])}

    # Open the trade
    trade = await trading_engine.open_trade(alert_uuid, {
        "ticker": alert["ticker"],
        "direction": alert["direction"],
        "price": float(alert["price"]),
        "confidence": alert["confidence"] or 0
    })

    # Announce via TTS
    msg = await trading_engine.format_trade_open_for_tts(trade)
    voice = select_voice(msg)
    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "🎯"))

    return {
        "status": "opened",
        "trade_id": str(trade["id"]),
        "alert_id": alert_id,
        "direction": alert["direction"],
        "strike": float(trade["strike"]),
        "entry_option_price": float(trade["entry_option_price"])
    }


@app.post("/trades/manual", tags=["Trading"])
async def open_manual_trade(request: Request):
    """
    Manually open a trade without an alert.
    Bypasses confidence threshold and max trades check.
    Does not create alert or confidence entries.

    Body: {
        "ticker": "SPX" | "SPY",
        "account": "Demo" | "Brokerage" | "Roth IRA",
        "direction": "bullish" | "bearish",
        "price": 5950.25,
        "target_mode": "spx_price" | "option_pct",  # Optional, defaults to "option_pct"
        "spx_profit_target": 6050.0,  # Optional, SPX price for profit target (requires target_mode = "spx_price")
        "spx_stop_loss": 6020.0,      # Required if target_mode = "spx_price"
        "breakeven_mode": "option_pct" | "spx_price",  # Optional, defaults to "option_pct"
        "spx_breakeven_price": 6040.0  # Optional, SPX price for breakeven
    }
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    # Check if market is open
    if not trading_engine.is_market_hours():
        return {
            "error": "Market is closed",
            "message": "Cannot open trades outside market hours (9:30 AM - 4:00 PM ET)"
        }

    data = await request.json()
    ticker = data.get("ticker", "SPX")
    account_name = data.get("account")  # NEW: optional account selection
    direction = data.get("direction")
    price = data.get("price")
    entry_price_mode = data.get("entry_price_mode", "option")  # 'option' or 'spx'

    # SPX price management parameters
    target_mode = data.get("target_mode", "option_pct")
    spx_profit_target = data.get("spx_profit_target")
    spx_stop_loss = data.get("spx_stop_loss")
    breakeven_mode = data.get("breakeven_mode", "option_pct")
    spx_breakeven_price = data.get("spx_breakeven_price")

    if not direction:
        return {"error": "direction is required (bullish or bearish)"}

    if direction not in ["bullish", "bearish"]:
        return {"error": "direction must be 'bullish' or 'bearish'"}

    if not price:
        return {"error": "price is required"}

    # Validate SPX price mode
    if target_mode == "spx_price":
        if not spx_stop_loss:
            return {"error": "spx_stop_loss required when target_mode = 'spx_price'"}

        # Direction-specific validation
        if direction == "bullish":
            # Calls: stop must be below entry, target must be above entry
            if spx_stop_loss >= price:
                return {"error": "For calls, spx_stop_loss must be below current price"}
            if spx_profit_target and spx_profit_target <= price:
                return {"error": "For calls, spx_profit_target must be above current price"}
        else:
            # Puts: stop must be above entry, target must be below entry
            if spx_stop_loss <= price:
                return {"error": "For puts, spx_stop_loss must be above current price"}
            if spx_profit_target and spx_profit_target >= price:
                return {"error": "For puts, spx_profit_target must be below current price"}

    # Validate account if specified
    if account_name:
        account = trading_engine.trading_config.get_account(account_name)
        if not account:
            return {"error": f"Unknown account: {account_name}"}
        if not account.enabled:
            return {"error": f"Account disabled: {account_name}"}

    # Validate ticker
    allowed_tickers = trading_engine.config.get("allowed_tickers", [])
    if ticker not in allowed_tickers:
        return {"error": f"Ticker {ticker} not in allowed list: {allowed_tickers}"}

    # Manual trades don't create alert entries or confidence records
    # This ensures they don't appear in the Alerts view
    alert_id = None
    confidence_id = None

    # Check if this should be a pending limit order
    # Get current market price to compare with requested price
    current_spx_price = get_cached_price(ticker)

    # Determine if this is a limit order (price differs from current by more than $0.25)
    is_limit_order = False
    if entry_price_mode == "spx" and current_spx_price:
        price_diff = abs(float(price) - current_spx_price)
        is_limit_order = price_diff > 0.25  # Tolerance of $0.25

    if is_limit_order:
        # Create pending order - will be triggered by price monitoring
        log_info(f"Creating pending {direction} order for {ticker} at SPX ${price} (current: ${current_spx_price:.2f})", "⏳")

        # Create pending trade
        pending_trade = await trading_engine.create_pending_trade(
            alert_id,
            {
                "ticker": ticker,
                "direction": direction,
                "price": float(price),
            },
            limit_price=float(price),
            entry_price_mode="limit_spx",
            confidence_id=confidence_id,
            account_name=account_name,
            ticker=ticker,
            target_mode=target_mode,
            spx_profit_target=spx_profit_target,
            spx_stop_loss=spx_stop_loss,
            breakeven_mode=breakeven_mode,
            spx_breakeven_price=spx_breakeven_price
        )

        # Announce pending order
        option_type = "call" if direction == "bullish" else "put"
        msg = f"Pending {ticker} {option_type} order at {price:.2f}. Current {current_spx_price:.2f}."
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⏳"))

        return {
            "status": "pending",
            "trade_id": str(pending_trade["id"]),
            "direction": direction,
            "limit_price": float(price),
            "current_price": current_spx_price,
            "ticker": ticker,
            "message": f"Pending {ticker} {option_type} order created at SPX ${price}"
        }

    # Open the trade immediately (market order)
    trade = await trading_engine.open_trade(
        alert_id,
        {
            "ticker": ticker,
            "direction": direction,
            "price": float(price),
        },
        confidence_id=confidence_id,
        account_name=account_name,
        ticker=ticker,
        target_mode=target_mode,
        spx_profit_target=spx_profit_target,
        spx_stop_loss=spx_stop_loss,
        breakeven_mode=breakeven_mode,
        spx_breakeven_price=spx_breakeven_price
    )

    # Announce via TTS
    msg = await trading_engine.format_trade_open_for_tts(trade)
    voice = select_voice(msg)
    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "🎯"))

    return {
        "status": "opened",
        "trade_id": str(trade["id"]),
        "direction": direction,
        "strike": float(trade["strike"]),
        "entry_option_price": float(trade["entry_option_price"]),
        "ticker": ticker,
        "target_mode": target_mode,
        "spx_profit_target": spx_profit_target,
        "spx_stop_loss": spx_stop_loss,
        "breakeven_mode": breakeven_mode,
        "spx_breakeven_price": spx_breakeven_price
    }


@app.post("/trades/confirm", tags=["Trading"])
async def confirm_trade(request: Request):
    """
    Confirm or decline a trade that requires confirmation (e.g., past last entry time).

    Body: {
        "alert_id": "uuid",
        "action": "confirm" | "decline",
        "alert": {...},
        "confidence_id": "uuid",
        "qualification_tags": [...]
    }
    """
    data = await request.json()
    alert_id = data.get("alert_id")
    action = data.get("action")  # "confirm" or "decline"

    if not alert_id or not action:
        return {"error": "alert_id and action required"}

    if action not in ["confirm", "decline"]:
        return {"error": "action must be 'confirm' or 'decline'"}

    if action == "decline":
        log_info(f"Trade declined by user: {alert_id}", "❌")
        return {"status": "declined", "alert_id": alert_id}

    # User confirmed - open the trade
    alert = data.get("alert", {})
    confidence_id_str = data.get("confidence_id")
    qualification_tags = data.get("qualification_tags", [])

    # Convert confidence_id to UUID if provided
    confidence_id = UUID(confidence_id_str) if confidence_id_str else None

    try:
        trade = await trading_engine.open_trade(
            UUID(alert_id),
            alert,
            confidence_id=confidence_id,
            qualification_tags=qualification_tags
        )

        # Broadcast trade update to WebSocket clients
        await broadcast_trade_update(trade)

        # Broadcast complete positions snapshot
        await broadcast_positions_snapshot(db_pool, trading_engine)

        # Announce via TTS
        msg = await trading_engine.format_trade_open_for_tts(trade)
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "🎯"))

        log_info(f"Trade confirmed and opened: {trade['id']}", "✅")

        return {
            "status": "confirmed",
            "trade_id": str(trade["id"]),
            "alert_id": alert_id
        }
    except Exception as e:
        log_error(f"Failed to open confirmed trade: {e}")
        return {"error": str(e)}


@app.patch("/trades/{trade_id}/mode", tags=["Trading"])
async def update_trade_mode(trade_id: str, request: Request):
    """
    Change management mode of an open trade.

    Body: {"mode": "runner"} or {"mode": "scalper"} etc.
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid trade_id format"}

    data = await request.json()
    new_mode = data.get("mode")

    if not new_mode:
        return {"error": "mode is required"}

    # Validate mode exists in config
    available_modes = config.get("trading", {}).get("modes", {}).keys()
    if new_mode not in available_modes:
        return {"error": f"Invalid mode. Available: {list(available_modes)}"}

    # Check trade exists and is open
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "open":
        return {"error": "Trade is not open", "status": trade["status"]}

    # Update mode
    await db_pool.execute(
        "UPDATE trades SET management_mode = $1 WHERE id = $2",
        new_mode, trade_uuid
    )

    log_info(f"Trade {trade_id} mode changed to {new_mode}", "⚙️")

    # Fetch updated trade and broadcast to WebSocket clients
    updated_trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )
    await broadcast_trade_update(dict(updated_trade))

    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous_mode": trade.get("management_mode"),
        "new_mode": new_mode
    }


@app.post("/trades/{trade_id}/close", tags=["Trading"])
async def close_trade_manually(trade_id: str):
    """
    Manually close an open trade.
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid tradeId format"}

    # Fetch the trade
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "open":
        return {"error": "Trade is not open", "status": trade["status"]}

    # Get current price from Schwab (not stale price_snapshots)
    try:
        current_price = Decimal(str(await get_current_spx_price(db_pool, trading_engine)))
    except ValueError as e:
        return {"error": str(e)}

    current_time = trading_engine._current_time()

    # Get exit quote - handle both simulated and live trades
    try:
        if trade.get("price_source") == "simulated":
            # For simulated trades, use current time as simulation timestamp
            exit_quote = await trading_engine._get_option_quote(
                current_price,
                trade["strike"],
                trade["option_type"],
                current_time,
                simulation_timestamp=datetime.now(trading_engine.tz)
            )
        else:
            # For live trades, get the Schwab client for this trade's account
            trade_client = trading_engine.schwab_clients.get(trade.get("schwab_account"))
            exit_quote = await trading_engine._get_option_quote(
                current_price,
                trade["strike"],
                trade["option_type"],
                current_time,
                option_symbol=trade.get("option_symbol"),
                schwab_client=trade_client
            )
    except (ValueError, Exception) as e:
        log_error(f"Failed to get exit quote for manual close: {e}")
        return {"error": f"Cannot get exit price: {str(e)}. Check Schwab authentication."}

    # Close the trade
    closed = await trading_engine.close_trade(
        trade_uuid,
        current_price,
        exit_quote,
        "manual"
    )

    # Broadcast trade update to WebSocket clients
    await broadcast_trade_update(closed)

    # Broadcast complete positions snapshot
    await broadcast_positions_snapshot(db_pool, trading_engine)

    # Announce via TTS
    msg = trading_engine.format_trade_close_for_tts(closed)
    voice = select_voice(msg)
    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, select_icons(msg)))

    return {
        "status": "closed",
        "trade_id": trade_id,
        "exit_reason": "manual",
        "exit_price": float(current_price),
        "exit_option_price": float(exit_quote.price),
        "pnl_pct": float(closed["option_pnl_pct"]),
        "pnl_dollars": float(closed["option_pnl_dollars"])
    }


@app.post("/trades/close-all", tags=["Trading"])
async def close_all_trades_manually():
    """
    Manually close all open trades.
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    # Get current SPX price from Schwab (live data, not stale price_snapshots)
    try:
        current_price = Decimal(str(await get_current_spx_price(db_pool, trading_engine)))
    except ValueError as e:
        return {"error": str(e)}

    current_time = trading_engine._current_time()

    # Get all open trades
    trades = await trading_engine.get_open_trades()

    if not trades:
        return {"status": "ok", "message": "No open trades", "closed": 0}

    closed_trades = []

    for trade in trades:
        # Get Schwab client for this trade's account
        trade_client = trading_engine.schwab_clients.get(trade.get("schwab_account"))

        # Get exit quote with appropriate parameters based on trade type
        if trade.get("price_source") == "simulated":
            # For simulated trades, use current time as simulation timestamp
            exit_quote = await trading_engine._get_option_quote(
                current_price,
                trade["strike"],
                trade["option_type"],
                current_time,
                simulation_timestamp=datetime.now(trading_engine.tz)
            )
        else:
            # For live trades, use schwab client and option symbol
            exit_quote = await trading_engine._get_option_quote(
                current_price,
                trade["strike"],
                trade["option_type"],
                current_time,
                option_symbol=trade.get("option_symbol"),
                schwab_client=trade_client
            )

        # Close the trade
        closed = await trading_engine.close_trade(
            trade["id"],
            current_price,
            exit_quote,
            "manual"
        )

        # Broadcast trade update to WebSocket clients
        await broadcast_trade_update(closed)

        closed_trades.append({
            "trade_id": str(trade["id"]),
            "option_type": trade["option_type"],
            "strike": float(trade["strike"]),
            "pnl_pct": float(closed["option_pnl_pct"]),
            "pnl_dollars": float(closed["option_pnl_dollars"])
        })

        # Announce via TTS
        msg = trading_engine.format_trade_close_for_tts(closed)
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, select_icons(msg)))

    # Broadcast complete positions snapshot after all trades closed
    await broadcast_positions_snapshot(db_pool, trading_engine)

    total_pnl = sum(t["pnl_dollars"] for t in closed_trades)

    return {
        "status": "closed",
        "count": len(closed_trades),
        "total_pnl_dollars": round(total_pnl, 2),
        "trades": closed_trades
    }


@app.get("/reports", tags=["Reports"])
async def get_available_reports():
    """Get list of available report dates."""
    await get_db_pool()

    reports = await db_pool.fetch("""
        SELECT report_date, total_trades, win_rate, total_pnl_dollars
        FROM daily_reports
        ORDER BY report_date DESC
        LIMIT 30
    """)

    return [dict(r) for r in reports]


@app.get("/report", tags=["Reports"])
async def get_report(report_date: str = None):
    """Get daily report."""
    if not trading_engine:
        return {"error": "Trading not initialized"}
    rd = date.fromisoformat(report_date) if report_date else None
    return await trading_engine.generate_daily_report(rd)


@app.post("/eod", tags=["Reports"])
async def trigger_eod(request: Request):
    """Trigger end-of-day close."""
    if not trading_engine:
        return {"error": "Trading not initialized"}

    data = {}
    try:
        data = await request.json()
    except:
        pass

    price = data.get("price")
    if not price:
        # Get current SPX price from Schwab (live data, not stale price_snapshots)
        try:
            price = await get_current_spx_price(db_pool, trading_engine)
        except ValueError:
            return {"error": "No price available"}

    closed = await trading_engine.close_all_eod(price)
    report = await trading_engine.generate_daily_report()

    # Announce report via TTS
    if trading_engine.config.get("announce_report", True):
        tts_text = trading_engine.format_report_for_tts(report)
        notify(tts_text)

    return {"closed": len(closed), "report": report}


# ==============================================================================
# REPLAY MODE ENDPOINTS
# ==============================================================================

# Global replay engine instance
simulation_engine = None


@app.get("/data/gaps", tags=["Data"])
async def check_data_gaps(
    start_date: str,
    end_date: str,
    ticker: str = "SPX"
):
    """
    Check for data gaps in the specified date range.

    Query params:
        start_date: Start date (YYYY-MM-DD)
        end_date: End date (YYYY-MM-DD)
        ticker: Symbol to check (default: SPX)

    Returns:
        {
            "status": "ok" | "warning" | "blocked",
            "message": "...",
            "summary": {"total_gaps": N, "critical": N, "warning": N, "info": N},
            "gaps": {
                "alerts": [...],
                "option_quotes": [...],
                "price_snapshots": [...],
                "levels": [...]
            }
        }
    """
    await get_db_pool()

    try:
        from datetime import date as dt_date
        from core.data_gap_detector import DataGapDetector

        # Parse dates
        start = dt_date.fromisoformat(start_date)
        end = dt_date.fromisoformat(end_date)

        # Create detector and run checks
        detector = DataGapDetector(db_pool)
        report = await detector.generate_gap_report(start, end, ticker)

        return report

    except ValueError as e:
        return {"error": f"Invalid date format: {str(e)}"}
    except Exception as e:
        log_error(f"Failed to check data gaps: {e}")
        traceback.print_exc()
        return {"error": f"Failed to check data gaps: {str(e)}"}


@app.post("/simulation/start", tags=["Simulation"])
async def start_replay(request: Request):
    """
    Start a replay session.

    Body: {
        "start_time": "2024-12-18T10:00:00-08:00",
        "end_time": "2024-12-18T12:00:00-08:00",
        "speed": 3.0
    }
    """
    global simulation_engine

    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    data = await request.json()

    try:
        start_time = datetime.fromisoformat(data['start_time'])
        end_time = datetime.fromisoformat(data['end_time'])
        speed = data.get('speed', 1.0)

        # Create replay engine if needed
        if not simulation_engine:
            from simulation_engine import SimulationEngine
            # Create wrapper to pass kokoro_tts to process_and_broadcast_alert
            async def tts_wrapper(text, voice, icons):
                await process_and_broadcast_alert(kokoro_tts, text, voice, icons)
            simulation_engine = SimulationEngine(
                db_pool,
                trading_engine,
                broadcast_replay_message,
                tts_func=tts_wrapper
            )

        # Start replay
        session_id = await simulation_engine.start_replay(start_time, end_time, speed)

        log_info(f"Replay started: {session_id}")

        return {
            "status": "started",
            "session_id": str(session_id),
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "speed": speed
        }

    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        log_error(f"Failed to start replay: {e}")
        return {"error": f"Failed to start replay: {str(e)}"}


@app.post("/simulation/pause", tags=["Simulation"])
async def pause_replay():
    """Pause the current replay session."""
    if not simulation_engine:
        return {"error": "No replay session active"}

    try:
        await simulation_engine.pause()
        return {"status": "paused"}
    except RuntimeError as e:
        return {"error": str(e)}
    except Exception as e:
        log_error(f"Failed to pause replay: {e}")
        return {"error": f"Failed to pause: {str(e)}"}


@app.post("/simulation/resume", tags=["Simulation"])
async def resume_replay():
    """Resume the current replay session."""
    if not simulation_engine:
        return {"error": "No replay session active"}

    try:
        await simulation_engine.resume()
        return {"status": "resumed"}
    except RuntimeError as e:
        return {"error": str(e)}
    except Exception as e:
        log_error(f"Failed to resume replay: {e}")
        return {"error": f"Failed to resume: {str(e)}"}


@app.post("/simulation/stop", tags=["Simulation"])
async def stop_replay():
    """Stop the current replay session."""
    if not simulation_engine:
        return {"error": "No replay session active"}

    try:
        await simulation_engine.stop()
        return {"status": "stopped"}
    except Exception as e:
        log_error(f"Failed to stop replay: {e}")
        return {"error": f"Failed to stop: {str(e)}"}


@app.patch("/simulation/speed", tags=["Simulation"])
async def update_replay_speed(request: Request):
    """
    Update replay playback speed.

    Body: {"speed": 3.0}
    """
    if not simulation_engine:
        return {"error": "No replay session active"}

    data = await request.json()
    speed = data.get('speed', 1.0)

    try:
        await simulation_engine.set_speed(speed)
        return {"status": "ok", "speed": speed}
    except Exception as e:
        log_error(f"Failed to update speed: {e}")
        return {"error": f"Failed to update speed: {str(e)}"}


@app.get("/simulation/status", tags=["Simulation"])
async def get_replay_status():
    """Get current replay session status."""
    if not simulation_engine:
        return {"active": False}

    return simulation_engine.get_status()


@app.get("/backtest/available-dates", tags=["Backtesting"])
async def get_backtest_available_dates(days: int = 60):
    """Get dates that have sufficient data for backtesting."""
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    return await backtester.get_available_dates(db_pool, trading_engine.tz, days)


@app.post("/backtest", tags=["Backtesting"])
async def backtest_day(params: dict):
    """
    Backtest a single day or date range with alternate trading/signal_qualification parameters.

    Params:
        date: Single date (YYYY-MM-DD)
        date_range: {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}
        persist: What to save to database - "none" (default), "confidences", "trades", "all"
        signal_qualification: Override qualification config
        mode: Trading mode (scalper, runner, trailing, aggressive)
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    return await backtester.run_single_day(params, db_pool, trading_engine, config)


@app.post("/reset", tags=["Data Management"])
async def reset_daily_data(timestamp: int):
    """
    Reset all trading data for today.

    Requires a Unix timestamp within 5 seconds of current time to prevent accidental resets.

    Usage: curl -X POST "http://localhost:8000/reset?timestamp=$(date +%s)"
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    # Validate timestamp is within 5 seconds
    current_time = int(time.time())
    if abs(current_time - timestamp) > 5:
        return {
            "error": "Timestamp expired or invalid",
            "hint": f"Use current timestamp: {current_time}"
        }

    # Get today's date in trading timezone
    tz = trading_engine.tz
    today = datetime.now(tz).date()

    # Delete in order respecting foreign keys
    trades_deleted = await db_pool.execute("""
                                           DELETE
                                           FROM trades
                                           WHERE DATE(opened_at AT TIME ZONE $1) = $2
                                           """, str(tz), today)

    alerts_deleted = await db_pool.execute("""
                                           DELETE
                                           FROM alerts
                                           WHERE DATE(timestamp AT TIME ZONE $1) = $2
                                           """, str(tz), today)

    prices_deleted = await db_pool.execute("""
                                           DELETE
                                           FROM underlying_prices
                                           WHERE DATE(timestamp AT TIME ZONE $1) = $2
                                           """, str(tz), today)

    levels_deleted = await db_pool.execute("""
                                           DELETE
                                           FROM levels
                                           WHERE DATE(timestamp AT TIME ZONE $1) = $2
                                           """, str(tz), today)

    reports_deleted = await db_pool.execute("""
                                            DELETE
                                            FROM daily_reports
                                            WHERE report_date = $1
                                            """, today)

    return {
        "status": "reset complete",
        "date": today.isoformat(),
        "deleted": {
            "trades": trades_deleted,
            "alerts": alerts_deleted,
            "underlying_prices": prices_deleted,
            "levels": levels_deleted,
            "daily_reports": reports_deleted
        }
    }


# --- Startup Hook for WebSocket Server ---
# Startup event merged above - removed duplicate


async def option_quotes_scheduler():
    """
    Fetch and store option quotes during RTH.
    Updates database and in-memory cache for UI consumption.
    Also updates SPX price in underlying_prices_cache.
    Frequency controlled by simulation.quote_update_interval config.
    """
    global option_quotes_cache, underlying_prices_cache

    # Get update interval from config (default 30 seconds)
    update_interval = config.get("simulation", {}).get("quote_update_interval", 30)

    while True:
        await asyncio.sleep(update_interval)

        # Only during market hours
        if not trading_engine or not trading_engine.is_market_hours():
            continue

        if not schwab_client:
            continue

        try:
            # Get current SPX price
            current_price = schwab_client.get_underlying_price("$SPX")
            if not current_price:
                log_debug("Option quotes scheduler: No SPX price available")
                continue

            # Update SPX in underlying prices cache
            if "SPX" in underlying_prices_cache:
                underlying_prices_cache["SPX"]["price"] = current_price
                underlying_prices_cache["SPX"]["last_update"] = datetime.now()

                # Store in database
                try:
                    await db_pool.execute("""
                        INSERT INTO underlying_prices (timestamp, ticker, price, timeframe, source)
                        VALUES (NOW(), $1, $2, $3, $4)
                    """, "SPX", current_price, None, "Schwab")
                except Exception as db_err:
                    log_error(f"Failed to store SPX price: {db_err}")

                # Log price update
                log_info(f"Price update: SPX ${current_price:.2f} Schwab")

            log_debug(f"Option quotes scheduler: Fetching quotes for SPX @ ${current_price:.2f}")

            # Fetch quotes for both directions
            for direction in ["bullish", "bearish"]:
                contract_type = "CALL" if direction == "bullish" else "PUT"

                try:
                    # Get option chain
                    chain = schwab_client.get_option_chain(
                        symbol="$SPX",
                        contract_type=contract_type,
                        strike_count=5,  # ATM ±2
                        include_underlying_quote=True
                    )

                    if not chain:
                        continue

                    # Extract strikes and quotes
                    map_key = "callExpDateMap" if direction == "bullish" else "putExpDateMap"
                    exp_map = chain.get(map_key, {})

                    if not exp_map:
                        continue

                    # Get today's expiration (DTE0)
                    today_key = None
                    for exp_date in exp_map.keys():
                        if date.today().strftime("%Y-%m-%d") in exp_date:
                            today_key = exp_date
                            break

                    if not today_key:
                        today_key = list(exp_map.keys())[0]

                    strikes_data = exp_map[today_key]

                    # Find ATM strike
                    strikes = sorted([float(s) for s in strikes_data.keys()])
                    atm_strike = min(strikes, key=lambda x: abs(x - current_price))
                    atm_index = strikes.index(atm_strike)

                    # Build result strikes
                    result_strikes = []
                    for offset in range(-2, 3):  # ATM-2 to ATM+2
                        idx = atm_index + offset
                        if 0 <= idx < len(strikes):
                            strike = strikes[idx]
                            strike_key = f"{strike:.1f}"

                            options = strikes_data.get(strike_key, [])
                            if options:
                                option = options[0]
                                quote_data = {
                                    "strike": strike,
                                    "offset": offset,
                                    "bid": option.get("bid", 0),
                                    "ask": option.get("ask", 0),
                                    "mark": option.get("mark", 0),
                                    "last": option.get("last", 0),
                                    "delta": option.get("delta", 0),
                                    "symbol": option.get("symbol", "")
                                }
                                result_strikes.append(quote_data)

                                # Store in database
                                try:
                                    await db_pool.execute("""
                                        INSERT INTO option_quotes (
                                            timestamp, symbol, option_type, strike, underlying_price,
                                            bid, ask, mid, last, delta, ticker, source
                                        )
                                        VALUES (NOW(), $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                                        ON CONFLICT (timestamp, symbol) DO UPDATE SET
                                            bid = EXCLUDED.bid,
                                            ask = EXCLUDED.ask,
                                            mid = EXCLUDED.mid,
                                            last = EXCLUDED.last,
                                            delta = EXCLUDED.delta
                                    """,
                                        quote_data["symbol"],
                                        "c" if direction == "bullish" else "p",
                                        strike,
                                        current_price,
                                        quote_data["bid"],
                                        quote_data["ask"],
                                        quote_data["mark"],
                                        quote_data["last"],
                                        quote_data["delta"],
                                        "SPX",
                                        "schwab"
                                    )
                                except Exception as db_err:
                                    log_error(f"Failed to store option quote: {db_err}")

                    # Update cache
                    option_quotes_cache["SPX"][direction] = {
                        "strikes": result_strikes,
                        "underlying_price": current_price,
                        "atm_strike": atm_strike,
                        "last_update": datetime.now()
                    }

                except Exception as e:
                    log_error(f"Error fetching {direction} quotes: {e}")

            log_debug(f"Option quotes updated: {len(option_quotes_cache['SPX']['bullish']['strikes'])} calls, "
                     f"{len(option_quotes_cache['SPX']['bearish']['strikes'])} puts")

        except Exception as e:
            log_error(f"Option quotes scheduler error: {e}")


async def price_polling_scheduler():
    """
    Poll underlying prices (MES, MNQ, SPX) every N seconds.
    Updates in-memory cache and broadcasts to WebSocket clients.
    Interval configurable via trading.yml price_polling.interval_seconds

    DISABLED: Now using TradingView alerts for price streaming.
    """
    global underlying_prices_cache

    while True:
        # Get polling interval from config (default 30s)
        interval = config.get("price_polling", {}).get("interval_seconds", 30)
        await asyncio.sleep(interval)

        # Check if price polling is enabled
        if not config.get("price_polling", {}).get("enabled", False):
            continue

        # Check if any Schwab client is available
        if not schwab_client:
            continue

        try:
            # Poll each configured ticker
            for ticker, data in underlying_prices_cache.items():
                schwab_symbol = data["schwab_symbol"]

                try:
                    # Fetch price from Schwab
                    price = schwab_client.get_underlying_price(schwab_symbol)

                    if price:
                        # Update cache
                        underlying_prices_cache[ticker]["price"] = price
                        underlying_prices_cache[ticker]["last_update"] = datetime.now()

                        # Broadcast to WebSocket clients
                        await broadcast_price_update(ticker, price)

                        log_debug(f"Price updated: {ticker} ({schwab_symbol}) = {price:.2f}")

                except Exception as e:
                    log_error(f"Error fetching price for {ticker} ({schwab_symbol}): {e}")

        except Exception as e:
            log_error(f"Price polling scheduler error: {e}")


async def trade_monitor_scheduler():
    """
    Check open trades during market hours.
    Replaces SPX1.pine PRICE alerts for trade management.
    """
    # Get check interval from config (default 10 seconds for responsive stops)
    check_interval = config.get("simulation", {}).get("trade_check_interval", 10)

    while True:
        await asyncio.sleep(check_interval)

        # Only during market hours
        if not trading_engine or not trading_engine.is_market_hours():
            continue

        try:
            # Get current SPX price from Schwab API
            current_price = None
            if schwab_client:
                try:
                    current_price = schwab_client.get_underlying_price("$SPX")
                    log_debug(f"Trade monitor: SPX price from Schwab = {current_price}")

                    # Broadcast price to WebSocket clients for ManualTradeDialog
                    await broadcast_price_update("SPX", current_price)

                    # Broadcast position updates to keep Dashboard in sync
                    await broadcast_positions_snapshot(db_pool, trading_engine)
                except Exception as e:
                    log_warning(f"Failed to get SPX price from Schwab: {e}")

            # Fallback to a reasonable default if Schwab unavailable
            if current_price is None:
                log_warning("No Schwab price available, skipping trade checks")
                continue

            current_time = datetime.now(trading_engine.tz).time()

            # Check pending limit orders (trigger when price reached)
            triggered = await trading_engine.check_pending_trades("SPX", current_price)
            if triggered:
                for trade in triggered:
                    log_info(f"⚡ Limit order triggered: {trade['option_type'].upper()} {trade['strike']}")
                    msg = await trading_engine.format_trade_open_for_tts(trade)
                    voice = select_voice(msg)
                    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⚡"))

            # Check simulation trades (price-based monitoring)
            closed = await trading_engine.check_open_trades("SPX", current_price)

            # Check live trades (broker order status)
            live_closed = await trading_engine.check_live_trades("SPX")
            closed.extend(live_closed)

            # Check EOD risk close (12:59 PM PT)
            if current_time >= dt_time(12, 59):
                risk_closed = await trading_engine.close_risky_eod_positions(current_price)
                closed.extend(risk_closed)

            # Auto-settlement at market close (1:00 PM PT)
            if current_time >= trading_engine.market_close:
                settled = await trading_engine.close_all_eod(current_price)
                closed.extend(settled)

            if closed:
                log_info(f"Trade monitor: Checked trades at ${current_price:.2f}, closed {len(closed)}")

                # Announce closed trades
                for trade in closed:
                    msg = trading_engine.format_trade_close_for_tts(trade)
                    log_info(f"🔊 TTS: {msg}")
                    icons = select_icons(msg)
                    voice = select_voice(msg)
                    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, icons))

        except Exception as e:
            log_warning(f"Trade monitor error: {e}")


async def positions_update_scheduler():
    """Announce positions status every 15 minutes during market hours."""
    while True:
        await asyncio.sleep(60)  # Check every minute

        now = datetime.now(pytz.timezone("America/Los_Angeles"))

        # Skip on weekends
        if now.weekday() >= 5:  # Saturday = 5, Sunday = 6
            continue

        # Only during market hours
        if not trading_engine or not trading_engine.is_market_hours():
            continue

        # Every 15 minutes (on the quarter hour)
        if now.minute not in (0, 15, 30, 45):
            continue

        try:
            open_trades = await trading_engine.get_open_trades()

            # Get closed trades from today for daily totals
            today_start = datetime.now(pytz.timezone("America/Los_Angeles")).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            closed_trades = await db_pool.fetch(
                """
                SELECT option_pnl_pct, option_pnl_dollars
                FROM trades
                WHERE status = 'closed' AND closed_at >= $1
                """,
                today_start
            )

            # Calculate daily totals
            total_trades_today = len(open_trades) + len(closed_trades)
            closed_pnl = sum(float(t["option_pnl_dollars"] or 0) for t in closed_trades)

            if not open_trades:
                # No open positions, but show daily totals if there were trades
                if total_trades_today > 0:
                    day_pnl_word = "profit" if closed_pnl >= 0 else "loss"
                    notify(
                        f"You have no positions open. "
                        f"Today: {total_trades_today} {'trade' if total_trades_today == 1 else 'trades'}, "
                        f"{abs(closed_pnl):.0f} dollars {day_pnl_word}"
                    )
                else:
                    notify("You have no positions open")
            else:
                # Get current price from Schwab API (replaces SPX1.pine price snapshots)
                current_price = 0
                if schwab_client:
                    try:
                        current_price = schwab_client.get_underlying_price("$SPX")
                        log_debug(f"Positions update: SPX price from Schwab = {current_price}")
                    except Exception as e:
                        log_warning(f"Failed to get SPX price from Schwab for positions update: {e}")

                # Count calls vs puts
                calls = [t for t in open_trades if t["option_type"] == "call"]
                puts = [t for t in open_trades if t["option_type"] == "put"]

                # Count breakevens
                be_count = sum(1 for t in open_trades if t.get("breakeven_triggered"))

                # Calculate open P&L
                open_pnl = 0
                for trade in open_trades:
                    entry = float(trade["entry_option_price"])
                    quote = await trading_engine._get_option_quote(
                        Decimal(str(current_price)),
                        trade["strike"],
                        trade["option_type"],
                        trading_engine._current_time()
                    )
                    pnl_dollars = (float(quote.price) - entry) * 100
                    open_pnl += pnl_dollars

                # Calculate total day P&L
                total_day_pnl = open_pnl + closed_pnl

                # Build message
                count = len(open_trades)
                if calls and puts:
                    position_text = f"{len(calls)} calls and {len(puts)} puts"
                elif calls:
                    position_text = f"{count} {'call' if count == 1 else 'calls'}"
                else:
                    position_text = f"{count} {'put' if count == 1 else 'puts'}"

                be_text = ""
                if be_count > 0:
                    be_text = f", {be_count} moved to break even"

                open_pnl_word = "profit" if open_pnl >= 0 else "loss"
                day_pnl_word = "profit" if total_day_pnl >= 0 else "loss"

                notify(
                    f"You have {position_text} open{be_text}. "
                    f"Current {open_pnl_word}: {abs(open_pnl):.0f} dollars. "
                    f"Today: {total_trades_today} {'trade' if total_trades_today == 1 else 'trades'}, "
                    f"{abs(total_day_pnl):.0f} dollars {day_pnl_word}"
                )

            await asyncio.sleep(60)  # Don't trigger again this minute

        except Exception as e:
            log_error(f"Positions update error: {e}")


async def time_decay_warning_scheduler():
    """Announce time decay warning 30 minutes before market close (only if open positions)."""
    while True:
        now = datetime.now(pytz.timezone("America/Los_Angeles"))

        # Skip on weekends
        if now.weekday() >= 5:  # Saturday = 5, Sunday = 6
            await asyncio.sleep(60)
            continue

        # Warning time: 30 minutes before market close (12:30 PM PT)
        warning_time = dt_time(12, 30)

        if now.time().hour == warning_time.hour and now.time().minute == warning_time.minute:
            if trading_engine and db_pool:
                # Check if there are any open positions
                open_positions = await db_pool.fetch(
                    "SELECT id FROM trades WHERE status = 'open'"
                )

                if open_positions:
                    log_info("⚠️ Announcing time decay warning (30 min before close)")
                    notify("Market closes in 30 minutes. Time delay can greatly impact your open positions.")

            await asyncio.sleep(60)  # Don't trigger again this minute

        await asyncio.sleep(30)


async def announcement_scheduler():
    """Triggers scheduled announcements from voice.yml."""
    global voice_config

    if not voice_config or not voice_config.get("announcements"):
        log_info("Announcement scheduler: No announcements configured")
        return

    announcements = voice_config.get("announcements", [])
    holidays = set()
    early_close = set()

    # Parse holidays
    for d in voice_config.get("holidays", []):
        if isinstance(d, date):
            holidays.add(d)
        else:
            try:
                holidays.add(date.fromisoformat(str(d)))
            except:
                pass

    # Parse early close days
    for d in voice_config.get("early_close", []):
        if isinstance(d, date):
            early_close.add(d)
        else:
            try:
                early_close.add(date.fromisoformat(str(d)))
            except:
                pass

    day_map = {
        "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6
    }

    log_info(f"Announcement scheduler: Loaded {len(announcements)} announcements, "
             f"{len(holidays)} holidays, {len(early_close)} early close days")

    played_today = set()

    while True:
        now = datetime.now(pytz.timezone("America/Los_Angeles"))
        current_time = now.time()
        today = now.date()
        weekday = now.weekday()

        # Reset at midnight
        if current_time.hour == 0 and current_time.minute == 0:
            played_today = set()
            log_debug("Announcement scheduler: Reset played_today for new day")

        # Check each scheduled announcement
        for i, item in enumerate(announcements):
            try:
                # Parse time
                hour, minute = map(int, item["time"].split(":"))
                announcement_time = dt_time(hour, minute)

                # Check if it's time and not already played
                if (current_time.hour == announcement_time.hour and
                        current_time.minute == announcement_time.minute and
                        i not in played_today):

                    # Parse days
                    days = [day_map[d.lower()] for d in item.get("days", ["mon", "tue", "wed", "thu", "fri"])]

                    # Check if today is a scheduled day
                    if weekday not in days:
                        continue

                    # Check holiday skip
                    if item.get("skip_holidays", False) and today in holidays:
                        log_debug(f"Skipping announcement (holiday): {item['message'][:30]}...")
                        played_today.add(i)
                        continue

                    # Check early close conditions
                    is_early = today in early_close

                    if item.get("early_close_only", False) and not is_early:
                        played_today.add(i)
                        continue

                    if item.get("skip_early_close", False) and is_early:
                        log_debug(f"Skipping announcement (early close): {item['message'][:30]}...")
                        played_today.add(i)
                        continue

                    # All conditions met - send announcement
                    message = item["message"]
                    voice = voice_config.get("voices", {}).get("scheduled", DEFAULT_VOICE)

                    log_info(f"🔔 Triggering scheduled announcement: {message[:50]}...", "📢")
                    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, message, voice, "📢"))

                    played_today.add(i)

            except Exception as e:
                log_error(f"Error processing announcement {i}: {e}")
                traceback.print_exc()

        await asyncio.sleep(30)


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)