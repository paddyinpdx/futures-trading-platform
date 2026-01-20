import asyncio
import json
import os
import traceback
from typing import Optional

import asyncpg
import onnxruntime as rt
import uvicorn
import yaml
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from kokoro_onnx import Kokoro
from pydantic import ValidationError
from websockets import WebSocketServerProtocol
from websockets.server import serve as ws_serve

from brokers.schwab.auth import router as schwab_router
from brokers.schwab.client import SchwabClient
from core.alert_parser import is_level_alert
from core.trade_manager import TradeManager
from handlers.alerts import handle_level_alert, handle_trade_alert
from routers.accounts import router as accounts_router
from routers.alerts import router as alerts_router
from routers.backfill import router as backfill_router
from routers.backtest import router as backtest_router
from routers.conditions import router as conditions_router
from routers.gaps import router as gaps_router
from routers.levels import router as levels_router
from routers.positions import router as positions_router
from routers.settings import is_approval_required
from routers.settings import router as settings_router
from routers.health import router as health_router
from routers.trading import router as trading_router
from routers.trading_profiles import router as trading_profiles_router
from routers.zones import router as zones_router
from schedulers import announcement_scheduler, schwab_auth_monitor
from schedulers.prices import price_polling_scheduler
from services.price_service import get_price_service
from schemas.webhook import TTSAnnounceRequest, WebhookPayload
from utils.broadcaster import add_websocket, remove_websocket
from utils.exceptions import KeryxError
from utils.logger import log_debug, log_error, log_info, log_warning
from utils.notify import notify
from utils.price_cache import (
    TICKER_MAP,
    create_spx_price_cache,
    create_underlying_prices_cache,
    load_latest_prices_from_db,
)
from utils.price_provider import CachePriceProvider
from utils.speech import DEFAULT_VOICE, ICON_INFO, process_and_broadcast_alert

DEBUG = os.getenv("DEBUG", "false").lower() in ("true", "1", "yes")

db_pool: Optional[asyncpg.Pool] = None
trading_engine: Optional[TradeManager] = None

# Cache for SPX opening price (fetched once per day)
spx_price_cache = create_spx_price_cache()

# Cache for underlying prices (MES, MNQ, SPX)
underlying_prices_cache = create_underlying_prices_cache()

# --- Configuration ---
WS_PORT = 8001
WS_HOST = "0.0.0.0"
MODEL_PATH = "./models/kokoro-v1.0.onnx"
VOICES_PATH = "./models/voices-v1.0.bin"
SAMPLE_RATE = 24000


def load_config() -> dict:
    """Load system configuration from YAML file."""
    config_paths = [
        "/config/system.yml",
        "./config/system.yml",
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

            # SAFETY CHECK: Verify database matches expected environment
            # This prevents test containers from accidentally connecting to production
            keryx_env = os.environ.get("KERYX_ENVIRONMENT", "production")
            async with db_pool.acquire() as conn:
                db_name = await conn.fetchval("SELECT current_database()")
                if keryx_env == "test" and db_name != "keryx_test":
                    raise RuntimeError(
                        f"SAFETY VIOLATION: Test environment connected to '{db_name}' "
                        f"instead of 'keryx_test'. Refusing to start."
                    )
                if keryx_env == "production" and db_name == "keryx_test":
                    log_warning(f"Production environment connected to test database '{db_name}'")

            # Initialize Schwab clients for multi-account trading
            from utils.config import TradingConfig

            trading_config = TradingConfig(config.get("trading", {}))

            schwab_clients = {}

            # Skip Schwab client initialization if credentials are not configured
            # (e.g., in test environments)
            schwab_client_id = os.environ.get("SCHWAB_CLIENT_ID", "")
            if not schwab_client_id:
                log_info("Schwab client disabled - SCHWAB_CLIENT_ID not configured")
            else:
                for account in trading_config.accounts.values():
                    # Skip pure demo accounts (type == "demo")
                    if account.type == "demo":
                        log_info(f"Skipping Schwab client for demo account: {account.name}")
                        continue

                    try:
                        # Initialize Schwab client for pricing (and optionally trading if account_hash set)
                        schwab_clients[account.name] = SchwabClient(
                            token_path="/app/data/schwab_tokens.json",
                            account_hash=account.account_hash,  # None = pricing only, set = can place orders
                        )
                        if account.account_hash:
                            log_info(
                                f"Initialized Schwab client for account: {account.name} (pricing + trading)"
                            )
                        else:
                            log_info(
                                f"Initialized Schwab client for account: {account.name} (pricing only)"
                            )
                    except Exception as e:
                        log_error(f"Failed to initialize Schwab client for {account.name}: {e}")

            # Keep backward compatibility: set schwab_client to first non-demo client
            schwab_client = next(iter(schwab_clients.values()), None)

            # Create price provider for TradeManager (breaks circular import)
            price_provider = CachePriceProvider(underlying_prices_cache, TICKER_MAP)

            # Initialize ProfileConfigService and load active profile
            from services.profile_config import ProfileConfigService, set_profile_config_service

            system_config = {
                **config.get("trading", {}),
                "trade_alert_qualification": config.get("trade_alert_qualification", {}),
            }
            profile_config_service = ProfileConfigService(db_pool, system_config)
            await profile_config_service.load_active_profile()
            set_profile_config_service(profile_config_service)

            # Initialize trade manager with profile-merged config
            engine_config = await profile_config_service.get_config()
            trading_engine = TradeManager(db_pool, engine_config, schwab_clients, price_provider)

            # Initialize PriceService (singleton for unified price operations)
            from services.price_service import init_price_service

            init_price_service(
                get_db_pool=_get_db_pool,
                get_schwab_client=_get_schwab_client,
                underlying_prices_cache=underlying_prices_cache,
                get_trading_engine=_get_trading_engine,
                get_kokoro_tts=_get_kokoro_tts,
            )

            # Store in app.state for dependency injection in routers
            app.state.db_pool = db_pool
            app.state.trading_engine = trading_engine
            app.state.config = config
            app.state.schwab_client = schwab_client
            app.state.schwab_clients = schwab_clients
            app.state.profile_config_service = profile_config_service

            profile_name = (
                await profile_config_service.get_active_profile_name() or "system defaults"
            )
            log_info(f"Database connected, trade manager initialized with profile: {profile_name}")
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


@app.exception_handler(KeryxError)
async def keryx_exception_handler(request: Request, exc: KeryxError):
    """Handle custom Keryx exceptions with structured responses."""
    log_error(f"KeryxError on {request.url.path}: [{exc.code}] {exc.message}")

    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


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
        content={
            "error": "internal_error",
            "code": "INTERNAL_ERROR",
            "message": error_msg,
            "path": request.url.path,
        },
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


# --- TradingView Webhook Endpoint ---
@app.post("/webhook/alert", tags=["Webhook"])
async def receive_tradingview_alert(request: Request):
    """
    Receives the HTTP POST request from TradingView.

    CRITICAL: This endpoint must NEVER return anything other than 200 for valid alerts.
    TradingView will retry failed webhooks, causing duplicate alerts.
    All errors must be logged and swallowed.

    Exception: Messages exceeding MAX_WEBHOOK_MESSAGE_LENGTH return 400 Bad Request
    without logging the content (to prevent log spam from malformed/malicious requests).

    SPX alerts with timestamps outside regular trading hours (6:30 AM - 1:00 PM PT)
    also return 400 Bad Request.
    """
    from fastapi.responses import JSONResponse

    from handlers.alerts import RTHValidationError
    from schemas.webhook import MAX_WEBHOOK_MESSAGE_LENGTH

    try:
        # Parse payload with fallback for malformed input
        payload = None
        message = None
        raw_payload = None

        # First, try to read the body (can only be read once)
        try:
            body = await request.body()
        except Exception:
            body = b""

        # Try JSON parsing
        try:
            if body:
                raw_payload = json.loads(body)
                # Check length before parsing to avoid logging huge messages
                raw_message = (
                    raw_payload.get("message", "") if isinstance(raw_payload, dict) else ""
                )
                if len(str(raw_message)) > MAX_WEBHOOK_MESSAGE_LENGTH:
                    return JSONResponse(
                        status_code=400,
                        content={
                            "error": f"Message exceeds maximum length of {MAX_WEBHOOK_MESSAGE_LENGTH} characters"
                        },
                    )
                payload = WebhookPayload(**raw_payload)
                message = payload.message
        except json.JSONDecodeError:
            # Not JSON - treat body as plain text message
            if body and len(body) > MAX_WEBHOOK_MESSAGE_LENGTH:
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": f"Message exceeds maximum length of {MAX_WEBHOOK_MESSAGE_LENGTH} characters"
                    },
                )
            message = body.decode("utf-8") if body else None
        except ValidationError:
            # JSON parsed but didn't match WebhookPayload schema
            # Try to extract message from raw_payload if it's a dict
            if isinstance(raw_payload, dict):
                msg = raw_payload.get("message")
                if msg is not None:
                    message = str(msg) if not isinstance(msg, str) else msg
            # If no message field, return OK (webhook must never fail for TradingView)

        if not message:
            return {"status": "ok", "message": "No message provided (ignored)"}

        await get_db_pool()

        # Route based on message type
        if is_level_alert(message):
            return await handle_level_alert(
                message=message,
                db_pool=db_pool,
                trading_engine=trading_engine,
                underlying_prices_cache=underlying_prices_cache,
                spx_price_cache=spx_price_cache,
                kokoro_tts=kokoro_tts,
            )
        else:
            return await handle_trade_alert(
                message=message,
                payload=payload,
                db_pool=db_pool,
                trading_engine=trading_engine,
                kokoro_tts=kokoro_tts,
                is_approval_required_func=is_approval_required,
                icon_info=ICON_INFO,
            )
    except RTHValidationError as e:
        # SPX alerts outside regular trading hours - return 400 Bad Request
        # This is fine because manual alerts don't come from TradingView
        log_info(f"RTH validation failed: {e}", "⚠️")
        return JSONResponse(
            status_code=400,
            content={"error": "rth_validation", "message": str(e)},
        )
    except Exception as e:
        # Log the error but NEVER return non-200 to TradingView
        log_error(f"Webhook error (returning 200 anyway): {type(e).__name__}: {e}")
        return {"status": "ok", "error": str(e)}


# --- Announcement Endpoint (no database storage) ---
@app.post("/tts/announce", tags=["TTS"])
async def announce(body: TTSAnnounceRequest):
    """
    TTS announcement endpoint for internal notifications.
    Does NOT store to database - use for scheduled announcements, status updates, etc.
    """
    voice = body.voice or DEFAULT_VOICE
    icons = body.icon or ICON_INFO

    log_info(f"Announcement: {body.message}", icons)

    # Broadcast TTS without storing to database
    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, body.message, voice, icons))

    return {"status": "ok", "action": "announced"}


# --- Router Registration ---
app.include_router(schwab_router)
app.include_router(settings_router)
app.include_router(trading_router)
app.include_router(alerts_router)
app.include_router(levels_router)
app.include_router(zones_router)
app.include_router(gaps_router)
app.include_router(conditions_router)
app.include_router(accounts_router)
app.include_router(health_router)
app.include_router(positions_router)
app.include_router(backtest_router)
app.include_router(backfill_router)
app.include_router(trading_profiles_router)

schwab_client: SchwabClient = None
schwab_clients: dict = {}  # Dictionary of account_name -> SchwabClient


# --- Accessor functions for schedulers ---
def _get_trading_engine():
    return trading_engine


def _get_schwab_client():
    return schwab_client


def _get_db_pool():
    return db_pool


def _get_kokoro_tts():
    return kokoro_tts


@app.on_event("startup")
async def startup_event():
    """Start background tasks on startup."""
    global kokoro_tts, schwab_monitor_task, ws_server_task, schwab_client, schwab_clients

    log_debug("startup_event starting")

    # Load TTS model (skip if DISABLE_TTS is set - used for tests)
    if os.environ.get("DISABLE_TTS", "").lower() in ("true", "1", "yes"):
        log_info("TTS disabled via DISABLE_TTS environment variable")
        kokoro_tts = None
    else:
        log_debug("Loading Kokoro model...")
        try:
            session = rt.InferenceSession(MODEL_PATH, providers=["CPUExecutionProvider"])
            kokoro_tts = Kokoro.from_session(session, VOICES_PATH)
            log_debug("Kokoro loaded successfully")
        except Exception as e:
            log_error(f"Kokoro failed: {e}")
            traceback.print_exc()
            kokoro_tts = None

    # Store in app.state for dependency injection
    app.state.kokoro_tts = kokoro_tts
    app.state.schwab_clients = schwab_clients
    app.state.price_cache = underlying_prices_cache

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
    asyncio.create_task(schwab_auth_monitor(_get_trading_engine, _get_kokoro_tts))
    log_info("Schwab auth monitor started", "🔐")

    # Load latest prices from database into cache (must complete before accepting requests)
    await get_db_pool()
    await load_latest_prices_from_db(db_pool, underlying_prices_cache, spx_price_cache)

    # Initialize event bus and register subscribers
    from events import init_event_bus
    from subscribers import register_price_subscribers

    event_bus = init_event_bus()
    event_bus.set_db_pool(db_pool)  # Enable event persistence
    register_price_subscribers(
        event_bus=event_bus,
        get_trading_engine=_get_trading_engine,
        get_db_pool=_get_db_pool,
        get_kokoro_tts=_get_kokoro_tts,
        get_profile_config_service=lambda: app.state.profile_config_service
        if hasattr(app.state, "profile_config_service")
        else None,
    )

    # Start schedulers
    def is_price_polling_enabled():
        trading_config = config.get("trading", {})
        polling_config = trading_config.get("price_polling", {})
        return polling_config.get("enabled", False)

    asyncio.create_task(
        price_polling_scheduler(
            price_service=get_price_service(),
            underlying_prices_cache=underlying_prices_cache,
            enabled_check=is_price_polling_enabled,
        )
    )
    # TTS-related schedulers (skip if TTS is disabled)
    if kokoro_tts:
        # Trade monitoring is now event-driven (triggered by PRICE alerts in alert handler)
        # Time-based events (settlement, EOD risk) are handled by TradeMonitoringService
        asyncio.create_task(announcement_scheduler(voice_config, _get_kokoro_tts))

    log_debug("startup_event complete")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
