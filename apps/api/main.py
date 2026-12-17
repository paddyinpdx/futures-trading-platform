import asyncio
import logging
import os
import traceback
from typing import TYPE_CHECKING, Any, Optional, cast

if TYPE_CHECKING:
    from brokers.ibkr.client import IBKRClient
    from services.ibkr_event_service import IBKREventService
    from services.ibkr_orders_reconciliation_service import IBKROrdersReconciliationService
    from services.ibkr_positions_reconciliation_service import IBKRPositionsReconciliationService
    from services.missing_broker_pnl_detector import MissingBrokerPnlDetector

import asyncpg
import uvicorn
import yaml
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from websockets.asyncio.server import ServerConnection, serve as ws_serve

from services.trading import TradeService
from routers.alerts import router as alerts_router
from routers.alerts_backfill import router as alerts_backfill_router
from routers.backtest import router as backtest_router
from routers.broker import router as broker_router
from routers.assessment import router as assessment_router
from routers.candles import router as candles_router
from routers.gaps import router as gaps_router
from routers.settings import router as settings_router
from routers.health import router as health_router
from routers.levels import router as levels_router
from routers.trading import router as trading_router
from routers.trading_profiles import router as trading_profiles_router
from routers.zones import router as zones_router
from schedulers import (
    announcement_scheduler,
    candle_close_scheduler,
    random_message_scheduler,
    wick_alert_scheduler,
)
from services.price_service import get_ibkr_ingest_service
from schemas.webhook import (
    PushNotificationRequest,
    ReconciliationAckRequest,
    TTSAnnounceRequest,
)
from services.broadcaster import add_websocket, remove_websocket
from config.loader import load_system_config
from middleware.auth import require_auth, validate_ws_token
from utils.exceptions import KeryxError
from utils.logger import log_debug, log_error, log_info, log_warning
from services.notification_service import notify

from services.price_provider import DbPriceProvider
from services.tts_service import announce as tts_announce

DEBUG = os.getenv("DEBUG", "false").lower() in ("true", "1", "yes")

db_pool: Optional[asyncpg.Pool] = None
trading_engine: Optional[TradeService] = None
ibkr_client: Optional["IBKRClient"] = None
price_provider: Optional[DbPriceProvider] = None
ibkr_event_service: Optional["IBKREventService"] = None
ibkr_positions_reconciliation_service: Optional["IBKRPositionsReconciliationService"] = None
ibkr_orders_reconciliation_service: Optional["IBKROrdersReconciliationService"] = None
missing_broker_pnl_detector: Optional["MissingBrokerPnlDetector"] = None

WS_PORT = 8001
WS_HOST = "0.0.0.0"


config: dict[str, Any] = {}  # Legacy — only used for broker config until IBKR setup is refactored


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

_init_lock = asyncio.Lock()


async def get_db_pool():
    """Lazy database connection - connects on first use."""
    global db_pool, trading_engine, ibkr_client, price_provider

    if db_pool is not None:
        return db_pool

    async with _init_lock:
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

            # Price provider created after PriceService init (needs latest_prices ref)

            from services.profile_config import (
                ProfileConfigService,
                ProfileValidationError,
                set_profile_config_service,
            )

            system_config = await load_system_config(db_pool)

            from services.pushover_service import configure_quiet_downgrade

            configure_quiet_downgrade(
                enabled=system_config.push_quiet_downgrade_enabled,
                start=system_config.push_quiet_start,
                end=system_config.push_quiet_end,
            )

            # ProfileConfigService needs system config as dict
            from domain.types import SystemConfigDict

            profile_config_dict: SystemConfigDict = {
                **system_config.model_dump(),
            }
            profile_config_service = ProfileConfigService(db_pool, profile_config_dict)
            await profile_config_service.load_active_profile()
            set_profile_config_service(profile_config_service)

            # If active profile is invalid, fail fast at startup
            try:
                profile_settings = await profile_config_service.get_profile_settings()
                # Build qualification config dict from profile settings
                # exclude alert_types (used for routing, not qualification scoring)
                qualification_config = profile_settings.qualification.model_dump(
                    exclude={"alert_types"}
                )
            except ProfileValidationError as e:
                log_error(f"STARTUP BLOCKED: Active profile is invalid - {e}")
                log_error("Fix the active profile or activate a valid profile before starting")
                raise SystemExit(1) from e

            broker_config = config.get("broker", {})
            ibkr_mode: str | None = (
                os.environ.get("IBKR_TRADING_MODE", broker_config.get("mode"))
                if (os.environ.get("IBKR_GATEWAY_HOST") or broker_config.get("gateway_host"))
                else None
            )

            trading_engine = TradeService(
                db_pool,
                system_config,
                price_provider,
                qualification_config,
                ibkr_client=None,  # Set after IBKRClient is created below
                ibkr_mode=ibkr_mode,
            )

            # Initialize IBKRClient from broker config (optional — app works without IBKR).
            # KERYX_FAKE_BROKER=1 also enables the block: FakeIB is substituted at
            # the ib_async.IB seam so the rest of the IBKR wiring runs unchanged
            # and the operator can drive a fake broker locally for manual testing.
            broker_config = config.get("broker", {})
            fake_broker = os.environ.get("KERYX_FAKE_BROKER") == "1"
            ibkr_enabled = (
                fake_broker
                or os.environ.get("IBKR_GATEWAY_HOST")
                or broker_config.get("gateway_host")
            )
            if ibkr_enabled:
                try:
                    from brokers.ibkr.client import IBKRClient

                    ibkr_host = os.environ.get(
                        "IBKR_GATEWAY_HOST", broker_config.get("gateway_host", "ib-gateway")
                    )
                    ibkr_mode = os.environ.get(
                        "IBKR_TRADING_MODE", broker_config.get("mode", "paper")
                    )
                    default_port = 4004 if ibkr_mode == "paper" else 4003
                    ibkr_port = int(
                        os.environ.get(
                            "IBKR_GATEWAY_PORT",
                            broker_config.get(
                                "paper_port" if ibkr_mode == "paper" else "live_port",
                                default_port,
                            ),
                        )
                    )
                    ibkr_client = IBKRClient(host=ibkr_host, port=ibkr_port)
                    if fake_broker:
                        # Swap the third-party ib_async.IB for our FakeIB. Real
                        # IBKRClient methods (place_native_bracket, modify_order,
                        # event callbacks, reconnect loop) all run unchanged
                        # against the substitute.
                        from sim.fake_ib import FakeIB

                        ibkr_client._ib = FakeIB()
                        # Re-bind disconnectedEvent handler to the substitute.
                        ibkr_client._ib.disconnectedEvent += ibkr_client._on_disconnect
                        log_info("KERYX_FAKE_BROKER=1 — IBKRClient bound to FakeIB substitute")
                    log_info(f"IBKRClient configured: {ibkr_host}:{ibkr_port} ({ibkr_mode})")

                    trading_engine._ibkr = ibkr_client

                    # Build the bracket controller now that ibkr_client exists.
                    # The TradeService constructor ran with ibkr_client=None, so
                    # bracket was None until this point.
                    from services.trading.bracket_controller import (
                        BracketController as _BracketController,
                    )

                    trading_engine.bracket = _BracketController(
                        ibkr_client,
                        trading_engine.trade_repo,
                        trading_engine._trade_logger,
                        exec_repo=trading_engine.repos.ibkr_executions,
                        keryx_orders_repo=trading_engine.repos.keryx_orders,
                        ibkr_orders_repo=trading_engine.repos.ibkr_orders,
                    )

                    # Initialize IBKR execution service for fill capture
                    from services.ibkr_event_service import (
                        IBKREventService as _IBKREventService,
                    )

                    global ibkr_event_service
                    ibkr_event_service = _IBKREventService(db_pool)
                    ibkr_client.set_fill_callback(ibkr_event_service.on_fill)
                    ibkr_client.set_commission_callback(ibkr_event_service.on_commission)
                    ibkr_client.set_order_event_callback(ibkr_event_service.on_order_event)
                    ibkr_event_service.set_finalize_callback(trading_engine.finalize_close)
                    ibkr_event_service.set_tp_fill_callback(trading_engine.handle_tp_fill)
                    ibkr_event_service.set_sl_fill_callback(trading_engine.handle_sl_fill)
                    ibkr_event_service.set_entry_fill_callback(trading_engine.bracket.on_entry_fill)
                    ibkr_event_service.set_manual_close_fill_callback(
                        trading_engine.handle_manual_close_fill
                    )
                    ibkr_event_service.set_partial_exit_fill_callback(
                        trading_engine.handle_keryx_partial_exit_fill
                    )
                    ibkr_event_service.set_terminal_status_callback(
                        trading_engine._finalize_if_ready
                    )

                    # Run initial order sync in the background so a slow IBKR
                    # roundtrip doesn't delay the API accepting webhooks.
                    async def _initial_order_sync() -> None:
                        try:
                            synced = await ibkr_event_service.sync_orders()
                            log_info(f"IBKR order capture: initial sync persisted {synced} orders")
                        except Exception as e:  # noqa: BLE001 - non-fatal background task
                            log_error(f"IBKR order capture: initial sync failed: {e}")

                    asyncio.create_task(_initial_order_sync())
                    log_info("IBKR execution service initialized")

                    from repositories.ibkr_errors import IbkrErrorRepository as _IbkrErrorsRepo
                    from repositories.ibkr_executions import (
                        IbkrExecutionsRepository as _TradeExecsIBKR,
                    )
                    from repositories.ibkr_orders import (
                        IbkrOrdersRepository as _IbkrOrdersRepo,
                    )
                    from repositories.keryx_orders import (
                        KeryxOrdersRepository as _KeryxOrdersRepo,
                    )
                    from repositories.trades import TradeRepository as _TradeRepo
                    from services.ibkr_orders_reconciliation_service import (
                        IBKROrdersReconciliationService as _IBKROrdersReconService,
                    )
                    from services.ibkr_positions_reconciliation_service import (
                        IBKRPositionsReconciliationService as _IBKRPositionsReconService,
                    )

                    global ibkr_positions_reconciliation_service
                    ibkr_positions_reconciliation_service = _IBKRPositionsReconService(
                        ibkr_client,
                        _TradeRepo(db_pool),
                        executions_repo=_TradeExecsIBKR(db_pool),
                        trade_service=trading_engine,
                        ibkr_orders_repo=_IbkrOrdersRepo(db_pool),
                    )

                    global ibkr_orders_reconciliation_service
                    ibkr_orders_reconciliation_service = _IBKROrdersReconService(
                        ibkr_client,
                        _KeryxOrdersRepo(db_pool),
                        _IbkrOrdersRepo(db_pool),
                        _IbkrErrorsRepo(db_pool),
                        _TradeRepo(db_pool),
                    )

                    from services.missing_broker_pnl_detector import (
                        MissingBrokerPnlDetector as _MissingBrokerPnlDetector,
                    )

                    global missing_broker_pnl_detector
                    missing_broker_pnl_detector = _MissingBrokerPnlDetector(
                        _TradeExecsIBKR(db_pool)
                    )

                    _te = trading_engine  # Capture for closure

                    def _on_rollover(ticker: str, old_sym: str, new_sym: str) -> None:
                        import asyncio

                        from services import rollover_service

                        pool = _get_db_pool()
                        if pool is None:
                            return
                        client = _get_ibkr_client()
                        old_price = client.get_price(ticker) if client else None

                        async def _handle() -> None:
                            # Wait briefly for new contract's first price tick
                            new_price = None
                            if client:
                                for _ in range(3):
                                    await asyncio.sleep(2)
                                    new_price = client.get_price(ticker)
                                    if new_price is not None:
                                        break
                            rid = await rollover_service.detect_rollover(
                                pool, ticker, old_sym, new_sym, old_price, new_price
                            )
                            if rid:
                                from services.rollover_service import get_active_adjustment

                                adj = get_active_adjustment(ticker)
                                if adj:
                                    await rollover_service.adjust_open_trades(
                                        _te, ticker, adj.offset_points
                                    )
                                msg = (
                                    f"Contract rollover detected for {ticker}. "
                                    f"Move TV alerts to new contract until continuous contract updates."
                                )
                                from services.tts_service import process_and_broadcast_alert

                                await process_and_broadcast_alert(msg)
                                from services.pushover_service import send_push

                                await send_push("Contract Rollover", msg, channel="alerts")

                        try:
                            loop = asyncio.get_running_loop()
                            loop.create_task(_handle())
                        except RuntimeError:
                            pass

                    ibkr_client.set_rollover_callback(_on_rollover)
                except Exception as e:  # noqa: BLE001 - IBKR is optional
                    log_warning(f"IBKRClient not available: {e}")
                    log_info(
                        "Continuing without IBKR — no live price streaming or order management"
                    )
            else:
                log_info(
                    "IBKR not configured (set IBKR_GATEWAY_HOST or broker.gateway_host to enable)"
                )

            from services.price_service import init_ibkr_ingest_service

            ps = init_ibkr_ingest_service(
                get_db_pool=_get_db_pool,
                get_ibkr_client=_get_ibkr_client,
            )

            from services.price_fetch_service import init_price_fetch_service

            init_price_fetch_service(get_db_pool=_get_db_pool)

            # Create price provider with in-memory latest_prices from ingest service.
            # Checks memory first (updated every 1s), falls back to DB.
            price_provider = DbPriceProvider(db_pool, latest_prices=ps.latest_prices)
            trading_engine.price_provider = price_provider

            app.state.db_pool = db_pool
            app.state.trading_engine = trading_engine
            app.state.config = config
            app.state.profile_config_service = profile_config_service

            profile_name = (
                await profile_config_service.get_active_profile_name() or "system defaults"
            )
            log_info(f"Database connected, trade service initialized with profile: {profile_name}")
            return db_pool
        except Exception as e:  # noqa: BLE001 - startup initialization failure
            log_error(f"Database connection failed: {e}")
            return None


openapi_tags = [
    {"name": "Alerts"},
    {"name": "Backtest"},
    {"name": "Broker"},
    {"name": "Candles"},
    {"name": "Gaps"},
    {"name": "Health"},
    {"name": "Levels"},
    {"name": "Settings"},
    {"name": "Trade Profiles"},
    {"name": "Trades"},
    {"name": "TTS"},
    {"name": "Zones"},
]

app = FastAPI(openapi_tags=openapi_tags, dependencies=[Depends(require_auth)])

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


async def audio_websocket_handler(websocket: ServerConnection):
    """Handles new WebSocket connections."""
    if os.environ.get("KERYX_ENVIRONMENT") == "production":
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(str(websocket.request.path if websocket.request else ""))
        params = parse_qs(parsed.query)
        token = params.get("token", [""])[0]

        if not await validate_ws_token(token):
            await websocket.close(4001, "Authentication required")
            return

    add_websocket(websocket)
    log_debug(f"Client connected: {websocket.remote_address}")
    try:
        await websocket.wait_closed()
    finally:
        remove_websocket(websocket)
        log_debug(f"Client disconnected: {websocket.remote_address}")


@app.post("/tts/announce", tags=["TTS"])
async def announce(body: TTSAnnounceRequest):
    """
    TTS announcement endpoint for internal notifications.
    Does NOT store to database - use for scheduled announcements, status updates, etc.
    """
    log_info(f"Announcement: {body.message}", body.icon or "📢")

    tts_announce(body.message, voice=body.voice, icons=body.icon)

    return {"status": "ok", "action": "announced"}


@app.post("/push", tags=["Push"])
async def push_notification(body: PushNotificationRequest):
    """Send an ad-hoc push notification via Pushover."""
    from services.pushover_service import send_push

    await send_push(
        title=body.title,
        message=body.message,
        channel=body.channel,
        priority=body.priority,
        retry=body.retry,
        expire=body.expire,
        sound=body.sound,
    )
    return {"status": "ok"}


@app.post("/reconciliation/ack", tags=["Reconciliation"])
async def reconciliation_ack(body: ReconciliationAckRequest):
    """Silence a reconciliation issue signature for N minutes."""
    if ibkr_positions_reconciliation_service is None:
        return {"status": "error", "message": "reconciliation service not running"}
    until = ibkr_positions_reconciliation_service.ack(body.signature, body.minutes)
    return {"status": "ok", "signature": body.signature, "acked_until": until.isoformat()}


@app.get("/reconciliation/status", tags=["Reconciliation"])
async def reconciliation_status():
    """Return current reconciliation issues (one-shot check, no alerting)."""
    if ibkr_positions_reconciliation_service is None:
        return {"status": "error", "message": "reconciliation service not running", "issues": []}
    issues = await ibkr_positions_reconciliation_service.run_once()
    return {
        "status": "ok",
        "issues": [
            {
                "kind": i.kind,
                "signature": i.signature,
                "summary": i.summary,
                "detail": i.detail,
            }
            for i in issues
        ],
    }


app.include_router(settings_router)
app.include_router(assessment_router)
app.include_router(trading_router)
app.include_router(alerts_router)
app.include_router(broker_router)
app.include_router(candles_router)
app.include_router(zones_router)
app.include_router(gaps_router)
app.include_router(levels_router)
app.include_router(health_router)
app.include_router(backtest_router)
app.include_router(alerts_backfill_router)
app.include_router(trading_profiles_router)

# FakeIB admin endpoints — only mounted in fake-broker mode. Endpoints
# self-gate too, so a mistakenly-mounted router still 404s in prod mode.
if os.environ.get("KERYX_FAKE_BROKER") == "1":
    from routers.admin_fake import router as admin_fake_router

    app.include_router(admin_fake_router)
    log_info("Mounted /admin/fake/* — FakeIB scenario knobs available for local testing")


def _get_trading_engine():
    return trading_engine


def _get_price_provider():
    return price_provider


def _get_ibkr_client() -> Optional["IBKRClient"]:
    return ibkr_client


def _get_db_pool():
    return db_pool


@app.on_event("startup")
async def startup_event():
    """Start background tasks on startup."""
    global ws_server_task, ibkr_client

    log_debug("startup_event starting")

    from services.pushover_service import configure as configure_pushover

    configure_pushover(
        alerts_token=os.environ.get("PUSHOVER_APP_TOKEN_ALERTS", ""),
        trades_token=os.environ.get("PUSHOVER_APP_TOKEN_TRADES", ""),
        user_key=os.environ.get("PUSHOVER_USER_KEY", ""),
    )

    tts_enabled = os.environ.get("DISABLE_TTS", "").lower() not in ("true", "1", "yes")
    if tts_enabled:
        import boto3

        app.state.polly_client = boto3.client(
            "polly", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-west-2")
        )
        log_info("TTS backend: AWS Polly")
    else:
        log_info("TTS disabled via DISABLE_TTS environment variable")

    # Start WebSocket server — suppress noisy handshake errors from the
    # websockets library (clients disconnecting mid-handshake is normal)
    logging.getLogger("websockets.server").setLevel(logging.CRITICAL)
    log_debug(f"Starting WebSocket server on port {WS_PORT}")

    async def run_ws_server():
        try:
            async with ws_serve(
                audio_websocket_handler,
                WS_HOST,
                WS_PORT,
                # Ping every 30s, allow 10s for pong — keeps alive through Cloudflare (100s idle timeout)
                ping_interval=30,
                ping_timeout=10,
            ):
                log_info(f"WebSocket server running on {WS_HOST}:{WS_PORT}")
                await asyncio.Future()
        except Exception as e:  # noqa: BLE001 - WebSocket server failure
            log_error(f"WebSocket server failed: {e}")
            traceback.print_exc()

    ws_server_task = asyncio.create_task(run_ws_server())

    await get_db_pool()

    # Connect to IBKR Gateway (non-blocking — polling loop will retry if this fails)
    if ibkr_client is not None:
        try:
            await ibkr_client.connect()

            if db_pool and ibkr_client.is_connected():
                try:
                    from services.position_reconciliation_service import (
                        PositionReconciliationService,
                    )

                    recon = PositionReconciliationService(db_pool, ibkr_client)
                    mismatches = await recon.check()
                    if mismatches:
                        for m in mismatches:
                            log_warning(
                                f"POSITION MISMATCH: {m['ticker']} "
                                f"IBKR={m['ibkr_quantity']} Keryx={m['keryx_quantity']}"
                            )
                        log_warning(
                            f"POSITION MISMATCH at startup: {len(mismatches)} ticker(s) diverge"
                        )
                    else:
                        log_info("Position reconciliation OK — IBKR and Keryx positions match")
                except Exception as e:  # noqa: BLE001 - reconciliation is advisory
                    log_warning(f"Startup reconciliation failed: {e}")

            # Reconcilers compare Keryx state to broker truth. In fake-broker
            # mode FakeIB doesn't yet track portfolio across fills, so the
            # positions reconciler would fire constant "drift" alerts. The
            # orders reconciler is similarly noisy without a complete broker
            # mirror. Skip both in fake mode — re-enable once FakeIB is
            # extended to model portfolio state from its fill stream.
            if os.environ.get("KERYX_FAKE_BROKER") != "1":
                if ibkr_positions_reconciliation_service is not None:
                    try:
                        ibkr_positions_reconciliation_service.start()
                    except Exception as e:  # noqa: BLE001 - poller start is best-effort
                        log_warning(f"Failed to start positions reconciliation poller: {e}")

                if ibkr_orders_reconciliation_service is not None:
                    try:
                        ibkr_orders_reconciliation_service.start()
                    except Exception as e:  # noqa: BLE001 - poller start is best-effort
                        log_warning(f"Failed to start orders reconciliation poller: {e}")

                if missing_broker_pnl_detector is not None:
                    try:
                        missing_broker_pnl_detector.start()
                    except Exception as e:  # noqa: BLE001 - poller start is best-effort
                        log_warning(f"Failed to start missing-broker-pnl detector: {e}")
            else:
                log_info("Reconcilers skipped (fake-broker mode)")

            if (
                trading_engine is not None
                and trading_engine.bracket is not None
                and ibkr_client is not None
                and ibkr_client.is_connected()
            ):
                try:
                    await trading_engine.bracket.recover_on_startup()
                except Exception as e:  # noqa: BLE001 - recovery is best-effort
                    log_warning(f"BracketController recovery failed: {e}")

        except Exception as e:  # noqa: BLE001 - IBKR connection failure at startup
            log_warning(f"IBKR Gateway not available at startup: {e}")
            log_info("Price polling will retry IBKR connection automatically")

    from events import init_event_bus
    from services.notification_preferences import init_notification_preferences
    from subscribers import register_subscribers, register_alert_subscribers

    init_notification_preferences(_get_db_pool)

    if db_pool:
        from repositories.system_settings import SystemSettingsRepository
        from services.notifications_settings import import_voice_yml_if_absent

        await import_voice_yml_if_absent(SystemSettingsRepository(db_pool), voice_config)

    event_bus = init_event_bus()
    event_bus.set_db_pool(db_pool)
    register_subscribers(
        event_bus=event_bus,
        get_trading_engine=_get_trading_engine,
        get_db_pool=_get_db_pool,
        get_profile_config_service=lambda: (
            app.state.profile_config_service
            if hasattr(app.state, "profile_config_service")
            else None
        ),
    )

    # Register alert subscribers for event-driven alert flow
    # AlertQualifierSubscriber: TradeAlertStoredEvent → qualification → TradeAlertQualifiedEvent
    # TradeOpeningSubscriber: TradeAlertQualifiedEvent → trade opening decision
    register_alert_subscribers(
        event_bus=event_bus,
        get_db_pool=_get_db_pool,
        get_profile_config_service=lambda: (
            app.state.profile_config_service
            if hasattr(app.state, "profile_config_service")
            else None
        ),
        get_trading_engine=_get_trading_engine,
        get_price_provider=_get_price_provider,
    )

    asyncio.create_task(get_ibkr_ingest_service().start_polling())

    # These consume alerts published by the webhook service
    from consumers import start_alert_consumers

    await start_alert_consumers(
        get_db_pool=_get_db_pool,
        get_trading_engine=_get_trading_engine,
    )

    if tts_enabled:
        # Trade monitoring is now event-driven (triggered by PRICE alerts in alert handler)
        # Time-based events (EOD close) are handled by TradeMonitoringService
        asyncio.create_task(announcement_scheduler())
        asyncio.create_task(random_message_scheduler())
        # Candle-close narrative TTS — gated by tts_candle_close_narrative pref.
        asyncio.create_task(candle_close_scheduler())

    # Always-on: announce + Pri-1 push when a 1H MNQ candle prints a >=100pt
    # wick. Self-no-ops if TTS/push are disabled, so it's safe outside the gate.
    asyncio.create_task(wick_alert_scheduler())

    log_debug("startup_event complete")


@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup on shutdown."""
    log_info("Shutdown initiated...")

    if missing_broker_pnl_detector is not None:
        await missing_broker_pnl_detector.stop()

    if ibkr_client is not None:
        await ibkr_client.disconnect()

    from consumers import stop_alert_consumers

    await stop_alert_consumers()

    log_info("Shutdown complete")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
