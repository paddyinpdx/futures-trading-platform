import asyncio
import os
import traceback
from typing import Any, Optional, cast

import asyncpg
import onnxruntime as rt
import uvicorn
import yaml  # type: ignore[import-untyped]
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from kokoro_onnx import Kokoro
from websockets import WebSocketServerProtocol  # type: ignore[attr-defined]
from websockets.server import serve as ws_serve  # type: ignore[attr-defined]

from brokers.schwab.auth import router as schwab_router
from brokers.schwab.client import SchwabClient
from services.trading import TradeService
from routers.accounts import router as accounts_router
from routers.alerts import router as alerts_router
from routers.alerts_backfill import router as alerts_backfill_router
from routers.backtest import router as backtest_router
from routers.conditions import router as conditions_router
from routers.errors import router as errors_router
from routers.gaps import router as gaps_router
from routers.levels import router as levels_router
from routers.settings import is_approval_required
from routers.settings import router as settings_router
from routers.health import router as health_router
from routers.trading import router as trading_router
from routers.trading_profiles import router as trading_profiles_router
from routers.zones import router as zones_router
from schedulers import announcement_scheduler, schwab_auth_monitor
from services.price_service import get_price_service
from schemas.webhook import TTSAnnounceRequest
from services.broadcaster import add_websocket, remove_websocket
from utils.config import load_config
from utils.exceptions import KeryxError
from utils.logger import log_debug, log_error, log_info, log_warning
from services.notification_service import notify
from services.price_cache import create_spx_price_cache, update_spx_price_cache
from services.price_provider import DbPriceProvider
from services.tts_service import DEFAULT_VOICE, ICON_INFO, process_and_broadcast_alert

DEBUG = os.getenv("DEBUG", "false").lower() in ("true", "1", "yes")

db_pool: Optional[asyncpg.Pool] = None
trading_engine: Optional[TradeService] = None

# Cache for SPX opening price (fetched once per day)
spx_price_cache = create_spx_price_cache()

# --- Configuration ---
WS_PORT = 8001
WS_HOST = "0.0.0.0"
MODEL_PATH = "./models/kokoro-v1.0.onnx"
VOICES_PATH = "./models/voices-v1.0.bin"
SAMPLE_RATE = 24000


config = load_config()


def load_voice_config() -> dict[str, Any]:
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
                return cast(dict[str, Any], voice_config or {})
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
                    except Exception as e:  # noqa: BLE001 - Schwab client init failure
                        log_error(f"Failed to initialize Schwab client for {account.name}: {e}")

            # Keep backward compatibility: set schwab_client to first non-demo client
            schwab_client = next(iter(schwab_clients.values()), None)

            # Create price provider for TradeManager (DB-backed, no cache)
            price_provider = DbPriceProvider(db_pool)

            # Initialize ProfileConfigService and load active profile
            from services.profile_config import (
                ProfileConfigService,
                ProfileValidationError,
                set_profile_config_service,
            )
            from utils.config_loader import load_system_config

            # Load SystemConfig from env vars + database + constants + YAML
            system_config = await load_system_config(db_pool)

            # ProfileConfigService needs system config as dict (legacy interface)
            # Convert typed SystemConfig back to dict for backward compatibility
            profile_config_dict = {
                **system_config.model_dump(),
                "trade_alert_qualification": config.get("trade_alert_qualification", {}),
            }
            profile_config_service = ProfileConfigService(db_pool, profile_config_dict)
            await profile_config_service.load_active_profile()
            set_profile_config_service(profile_config_service)

            # Initialize trade service with typed SystemConfig + profile settings
            # If active profile is invalid, fail fast at startup
            try:
                profile_settings = await profile_config_service.get_profile_settings()
                # Build qualification config dict from profile settings
                qualification_config = {
                    "min_qualified_trade_alert_score": profile_settings.qualification.min_qualified_trade_alert_score,
                    "level_context": profile_settings.qualification.level_context.model_dump(),
                    "fvg": profile_settings.qualification.fvg.model_dump(),
                    "hard_rejections": profile_settings.qualification.hard_rejections.model_dump(),
                    "conditions": profile_settings.qualification.conditions.model_dump(),
                }
            except ProfileValidationError as e:
                log_error(f"STARTUP BLOCKED: Active profile is invalid - {e}")
                log_error("Fix the active profile or activate a valid profile before starting")
                raise SystemExit(1) from e

            # Initialize ErrorService for centralized error reporting
            from events import get_event_bus
            from services.error_service import ErrorService

            error_service = ErrorService(db_pool, get_event_bus())

            trading_engine = TradeService(
                db_pool,
                system_config,
                schwab_clients,
                price_provider,
                qualification_config,
                error_service,
            )

            # Initialize PriceService (singleton for unified price operations)
            from services.price_service import init_price_service

            init_price_service(
                get_db_pool=_get_db_pool,
                get_schwab_client=_get_schwab_client,
                get_trading_engine=_get_trading_engine,
                get_kokoro_tts=_get_kokoro_tts,
                get_error_service=_get_error_service,
            )

            # Store in app.state for dependency injection in routers
            app.state.db_pool = db_pool
            app.state.trading_engine = trading_engine
            app.state.config = config
            app.state.schwab_client = schwab_client
            app.state.schwab_clients = schwab_clients
            app.state.profile_config_service = profile_config_service
            app.state.error_service = error_service

            profile_name = (
                await profile_config_service.get_active_profile_name() or "system defaults"
            )
            log_info(f"Database connected, trade service initialized with profile: {profile_name}")
            return db_pool
        except Exception as e:  # noqa: BLE001 - startup initialization failure
            log_error(f"Database connection failed: {e}")
            return None


# --- Global State ---

# Define tags in alphabetical order for OpenAPI/Swagger UI
openapi_tags = [
    {"name": "Accounts"},
    {"name": "Alerts"},
    {"name": "Backtest"},
    {"name": "Conditions"},
    {"name": "Errors"},
    {"name": "Gaps"},
    {"name": "Health"},
    {"name": "Levels"},
    {"name": "Schwab"},
    {"name": "Settings"},
    {"name": "Trade Profiles"},
    {"name": "Trades"},
    {"name": "TTS"},
    {"name": "Zones"},
]

app = FastAPI(openapi_tags=openapi_tags)

# CORS middleware for development (allow any localhost port)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^http://localhost:\d+$",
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

    # Report to ErrorService so it appears on the Errors page
    error_service = _get_error_service()
    if error_service:
        try:
            await error_service.report_error(
                exception=exc,
                context="api_endpoint",
                error_code="UNHANDLED_EXCEPTION",
                details={"path": request.url.path, "method": request.method},
                notify_user=False,  # TTS handled separately below
            )
        except Exception:  # noqa: BLE001 - prevent error cascade
            pass  # Don't let error reporting cause more errors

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


kokoro_tts: Optional[Kokoro] = None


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
app.include_router(backtest_router)
app.include_router(alerts_backfill_router)
app.include_router(trading_profiles_router)
app.include_router(errors_router)

schwab_client: Optional[SchwabClient] = None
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


def _get_error_service():
    return app.state.error_service if hasattr(app.state, "error_service") else None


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
        except Exception as e:  # noqa: BLE001 - TTS model load failure
            log_error(f"Kokoro failed: {e}")
            traceback.print_exc()
            kokoro_tts = None

    # Store in app.state for dependency injection
    app.state.kokoro_tts = kokoro_tts
    app.state.schwab_clients = schwab_clients

    # Start WebSocket server
    log_debug(f"Starting WebSocket server on port {WS_PORT}")

    async def run_ws_server():
        try:
            async with ws_serve(audio_websocket_handler, WS_HOST, WS_PORT):
                log_info(f"WebSocket server running on {WS_HOST}:{WS_PORT}")
                await asyncio.Future()
        except Exception as e:  # noqa: BLE001 - WebSocket server failure
            log_error(f"WebSocket server failed: {e}")
            traceback.print_exc()

    ws_server_task = asyncio.create_task(run_ws_server())

    # Start Schwab auth monitor
    asyncio.create_task(schwab_auth_monitor(_get_trading_engine, _get_kokoro_tts))
    log_info("Schwab auth monitor started", "🔐")

    # Load SPX reference price from database (must complete before accepting requests)
    await get_db_pool()
    from datetime import datetime
    from repositories.prices import PriceRepository

    price_repo = PriceRepository(db_pool)
    today = datetime.now().date()
    spx_ref_price = await price_repo.get_reference_price_for_date("SPX", "TV-CAG", today)
    update_spx_price_cache(spx_price_cache, spx_ref_price)

    # Initialize event bus and register subscribers
    from events import init_event_bus
    from subscribers import register_price_subscribers, register_alert_subscribers
    from services.level_touch_detector import LevelTouchConfig

    event_bus = init_event_bus()
    event_bus.set_db_pool(db_pool)  # Enable event persistence

    def _get_level_touch_config() -> LevelTouchConfig | None:
        """Get level touch config from active profile."""
        if not hasattr(app.state, "profile_config_service"):
            return None
        pcs = app.state.profile_config_service
        if not pcs or not pcs._profile_settings:
            return None

        settings = pcs._profile_settings
        alert_types = settings.qualification.alert_types

        # Check if level_reversal is enabled
        if not alert_types.level_reversal.enabled:
            return None

        # Build config from profile's level_reversal_strategy
        strategy = settings.level_reversal_strategy
        return LevelTouchConfig(
            enabled=True,
            levels=strategy.levels,
            min_travel_points=strategy.min_travel_points,
            touch_threshold_points=strategy.touch_threshold_points,
            raw_score=strategy.raw_score,
        )

    register_price_subscribers(
        event_bus=event_bus,
        get_trading_engine=_get_trading_engine,
        get_db_pool=_get_db_pool,
        get_kokoro_tts=_get_kokoro_tts,
        get_profile_config_service=lambda: app.state.profile_config_service
        if hasattr(app.state, "profile_config_service")
        else None,
        get_error_service=_get_error_service,
        get_level_touch_config=_get_level_touch_config,
    )

    # Register alert subscribers for event-driven alert flow
    # AlertQualifierSubscriber: TradeAlertStoredEvent → qualification → TradeAlertQualifiedEvent
    # TradeOpeningSubscriber: TradeAlertQualifiedEvent → trade opening decision
    register_alert_subscribers(
        event_bus=event_bus,
        get_db_pool=_get_db_pool,
        get_profile_config_service=lambda: app.state.profile_config_service
        if hasattr(app.state, "profile_config_service")
        else None,
        get_trading_engine=_get_trading_engine,
        get_error_service=_get_error_service,
    )

    # Start price polling (always enabled during market hours)
    asyncio.create_task(get_price_service().start_polling())

    # Start alert consumers (Redis Stream consumers)
    # These consume alerts published by the webhook service
    from consumers import start_alert_consumers

    await start_alert_consumers(
        get_db_pool=_get_db_pool,
        get_trading_engine=_get_trading_engine,
        get_kokoro_tts=_get_kokoro_tts,
        spx_price_cache=spx_price_cache,
        is_approval_required_func=is_approval_required,
    )

    # TTS-related schedulers (skip if TTS is disabled)
    if kokoro_tts:
        # Trade monitoring is now event-driven (triggered by PRICE alerts in alert handler)
        # Time-based events (EOD close) are handled by TradeMonitoringService
        asyncio.create_task(announcement_scheduler(voice_config, _get_kokoro_tts))

    log_debug("startup_event complete")


@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup on shutdown."""
    log_info("Shutdown initiated...")

    # Stop alert consumers
    from consumers import stop_alert_consumers

    await stop_alert_consumers()

    log_info("Shutdown complete")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
