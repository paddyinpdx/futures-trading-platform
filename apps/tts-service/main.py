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

from logger import log_info, log_debug, log_error, log_warning
from notify import notify
from schwab_auth import router as schwab_router
from schwab_client import SchwabClient
from trade_manager import TradeManager
from alert_parser import is_level_alert, parse_level_alert, parse_trade_alert, extract_price_from_message, DEFAULT_LEVEL_NAMES
from signal_qualifier import SignalQualifier
from pnl_calculator import calculate_pnl
from exit_checker import check_exit_conditions

DEBUG = os.getenv("DEBUG", "false").lower() in ("true", "1", "yes")

db_pool: Optional[asyncpg.Pool] = None
trading_engine: Optional[TradeManager] = None

# Runtime setting: require approval for all trades (creates pending orders instead)
require_approval_enabled: bool = False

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

# Voice configuration
# See https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX#voicessamples
DEFAULT_VOICE = "af_sarah"
VOICE_BULLISH = "af_heart"
VOICE_BEARISH = "am_onyx"

# How to speak acronyms
# - Value is None: speak as a word ("VWAP" → "vwap")
# - Value is str: expand to phrase ("VAH" → "Value Area High")
# - Not in dict: spell out ("EMA" → "E M A")
ACRONYM_SPEECH = {
    # Speak as words
    "VWAP": None,
    "POC": None,

    # Spell out letter by letter
    "EMA": "E M A",
    "SMA": "S M A",

    # Expand to phrases
    "DZ": "Demand Zone",
    "SZ": "Supply Zone",
    "VAH": "Value Area High",
    "VAL": "Value Area Low",
    "ONH": "Overnight High",
    "ONL": "Overnight Low",
    "HOD": "High of Day",
    "LOD": "Low of Day",
    "ATH": "All-Time High",
    "ATL": "All-Time Low",
}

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
            from config_loader import TradingConfig
            trading_config = TradingConfig(config.get("trading", {}))

            schwab_clients = {}
            for account in trading_config.accounts.values():
                # Skip pure demo accounts (type == "demo")
                if account.type == "demo":
                    log_info(f"📝 Skipping Schwab client for demo account: {account.name}")
                    continue

                try:
                    # Initialize Schwab client for pricing (and optionally trading if account_hash set)
                    schwab_clients[account.name] = SchwabClient(
                        token_path="/app/data/schwab_tokens.json",
                        account_hash=account.account_hash  # None = pricing only, set = can place orders
                    )
                    if account.account_hash:
                        log_info(f"🔐 Initialized Schwab client for account: {account.name} (pricing + trading)")
                    else:
                        log_info(f"📊 Initialized Schwab client for account: {account.name} (pricing only)")
                except Exception as e:
                    log_error(f"Failed to initialize Schwab client for {account.name}: {e}")

            # Keep backward compatibility: set schwab_client to first non-demo client
            schwab_client = next(iter(schwab_clients.values()), None)

            # Initialize trade manager with all Schwab clients
            engine_config = {**config.get("trading", {}), "signal_qualification": config.get("signal_qualification", {})}
            trading_engine = TradeManager(db_pool, engine_config, schwab_clients)

            log_info("✅ Database connected, trade manager initialized with multi-account support")
            return db_pool
        except Exception as e:
            log_error(f"Database connection failed: {e}")
            return None

def normalize_for_speech(text: str) -> str:
    """Convert text to more speakable format."""
    result = text

    # 1. DECIMAL NUMBERS: "2.5" → "2 point 5"
    result = re.sub(r'(\d+)\.(\d+)', r'\1 point \2', result)

    # 2. PERCENTAGES: "50%" → "50 percent"
    result = re.sub(r'(\d+)%', r'\1 percent', result)

    # 3. DOLLAR AMOUNTS: "$500" → "500 dollars"
    result = re.sub(r'\$(\d+(?:,\d{3})*(?:\.\d{2})?)', r'\1 dollars', result)

    # 4. TIMEFRAMES: "5m" → "5 minutes", "1h" → "1 hour"
    timeframe_map = {
        's': ('second', 'seconds'),
        'm': ('minute', 'minutes'),
        'h': ('hour', 'hours'),
        'd': ('day', 'days'),
        'w': ('week', 'weeks'),
    }

    def expand_timeframe(match):
        num = match.group(1)
        unit = match.group(2).lower()
        if unit in timeframe_map:
            singular, plural = timeframe_map[unit]
            return f"{num} {singular if num == '1' else plural}"
        return match.group(0)

    result = re.sub(r'\b(\d+)([smhdw])\b', expand_timeframe, result, flags=re.IGNORECASE)

    # 5. TICKER SYMBOLS: "MES1!" → "M E S 1!", "NQ1" → "N Q 1"
    # Requires numbers to distinguish from acronyms like VWAP
    def space_ticker(match):
        letters = match.group(1)
        numbers = match.group(2)
        punct = match.group(3) or ""
        spaced_letters = " ".join(letters)
        return f"{spaced_letters} {numbers}{punct}"

    result = re.sub(r'\b([A-Z]{2,})(\d+)([!?]?)\b', space_ticker, result)

    # 6. ACRONYMS: Expand, preserve, or spell out
    def transform_acronym(match):
        acronym = match.group(0)
        if acronym in ACRONYM_SPEECH:
            expansion = ACRONYM_SPEECH[acronym]
            return acronym if expansion is None else expansion
        return " ".join(acronym)  # Spell out unknown acronyms

    result = re.sub(r'\b[A-Z]{2,}\b', transform_acronym, result)

    # 7. LARGE NUMBERS: "1234" → "12 34", "12345" → "12 3 45"
    def phoneticize_number(match):
        num = match.group(0)
        n = len(num)
        if n <= 3:
            return num

        num_groups = (n + 1) // 2
        has_single = n % 2 == 1
        single_pos = num_groups // 2 if has_single else -1

        parts = []
        idx = 0
        for group_idx in range(num_groups):
            if group_idx == single_pos and has_single:
                parts.append(num[idx])
                idx += 1
            else:
                parts.append(num[idx:idx + 2])
                idx += 2

        return " ".join(parts)

    result = re.sub(r'\b\d{4,}\b', phoneticize_number, result)

    # 8. LETTER-NUMBER COMBOS: "R1" → "R 1", "S2" → "S 2"
    result = re.sub(r'\b([A-Z])(\d+)\b', r'\1 \2', result)

    # 9. COMMON SYMBOLS
    result = result.replace("&", " and ")
    result = result.replace("+", " plus ")
    result = result.replace("->", " to ")
    result = result.replace("=>", " implies ")

    # 10. CLEAN UP: Collapse multiple spaces
    result = re.sub(r'\s+', ' ', result).strip()

    return result


# Icons configuration
ICON_INFO = "ℹ️"
ICON_BULLISH = "🟢"
ICON_BEARISH = "🔴"
ICON_SIGNAL = "💥"
ICON_OPPOSITE_BODY = "⇅"
ICON_MOMENTUM_UP = "⬆"
ICON_MOMENTUM_DOWN = "⬇"
ICON_MOVING_AVG = "📈"
ICON_GOLDEN_CROSS = "✨"
ICON_DEATH_CROSS = "💀"
ICON_LEVEL = "📏"
ICON_VWAP = "〰️"
ICON_COOLING = "❄️"
ICON_HEATING = "🌡️"
ICON_TREND_BULLISH = "📈"
ICON_TREND_BEARISH = "📉"
ICON_SQUEEZE_BULLISH = "🚀📈"
ICON_SQUEEZE_BEARISH = "🚀📉"
ICON_BREAKOUT = "🚀"
ICON_QUIET = "😴"
ICON_WARNING = "⚠️"
ICON_CHOP = "🔪"
ICON_EXHAUSTION = "😮‍💨"
ICON_CONVICTION = "💪"
ICON_EMERGING = "⚡"
ICON_APPROACH = "📍"
ICON_BOUNCE = "↩️"
ICON_BREAK = "💔"
ICON_RECLAIM = "🔄"

def select_icons(message: str) -> str:
    """
    Select icons based on message content.
    Returns concatenated icons string for logging.
    """
    msg_lower = message.lower()
    icons = []

    # 1. Direction detection (always first if present)
    is_bullish = "bullish" in msg_lower
    is_bearish = "bearish" in msg_lower

    if is_bullish:
        icons.append(ICON_BULLISH)
    elif is_bearish:
        icons.append(ICON_BEARISH)

    # 2. Keyword-based icons (order matters for readability)

    # Signal
    if "signal" in msg_lower:
        icons.append(ICON_SIGNAL)

    if "emerging" in msg_lower:
        icons.append(ICON_EMERGING)

    # 2. Level alert types
    if "approaching" in msg_lower:
        icons.append(ICON_APPROACH)

    if "bounced" in msg_lower:
        icons.append(ICON_BOUNCE)

    if "broke above" in msg_lower or "broke below" in msg_lower:
        icons.append(ICON_BREAK)

    if "reclaimed" in msg_lower or "false break" in msg_lower:
        icons.append(ICON_RECLAIM)

    # Opposite body
    if "opposite body" in msg_lower:
        icons.append(ICON_OPPOSITE_BODY)

    # Momentum / Pin bar (directional arrow)
    if "momentum" in msg_lower or "pin bar" in msg_lower:
        icons.append(ICON_MOMENTUM_UP if is_bullish else ICON_MOMENTUM_DOWN)

    # Moving averages (EMA/SMA) - but not if trend/trending (same icon)
    if ("ema" in msg_lower or "sma" in msg_lower) and "trend" not in msg_lower:
        icons.append(ICON_MOVING_AVG)

    # Golden cross
    if "golden cross" in msg_lower:
        icons.append(ICON_GOLDEN_CROSS)

    # Death cross
    if "death cross" in msg_lower:
        icons.append(ICON_DEATH_CROSS)

    if "dominant" in msg_lower:
        icons.append(ICON_CONVICTION)

    if "conviction" in msg_lower:
        icons.append(ICON_CONVICTION)

    # Levels: VAH, POC, VAL, RTH, Settlement
    level_keywords = ["vah", "poc", "val", " rth", "settlement"]
    if any(kw in msg_lower for kw in level_keywords):
        icons.append(ICON_LEVEL)

    # VWAP
    if "vwap" in msg_lower:
        icons.append(ICON_VWAP)

    # Cooling
    if "cooling" in msg_lower:
        icons.append(ICON_COOLING)

    # Heating
    if "heating" in msg_lower:
        icons.append(ICON_HEATING)

    # Trend / Trending
    if "trend" in msg_lower:
        if "bullish" in msg_lower:
            icons.append(ICON_TREND_BULLISH)
        if "bearish" in msg_lower:
            icons.append(ICON_TREND_BEARISH)

    # Breakout
    if "breakout" in msg_lower:
        icons.append(ICON_BREAKOUT)

    if "squeeze releasing bullish" in msg_lower:
        icons.append(ICON_SQUEEZE_BULLISH)

    if "squeeze releasing bearish" in msg_lower:
        icons.append(ICON_SQUEEZE_BEARISH)

    # Quiet
    if "quiet" in msg_lower:
        icons.append(ICON_QUIET)

    # Warning
    if "warning" in msg_lower:
        icons.append(ICON_WARNING)

    # Chop / Choppy
    if "chop" in msg_lower:
        icons.append(ICON_CHOP)

    # Exhaustion
    if "exhaustion" in msg_lower or "exhausted" in msg_lower:
        icons.append(ICON_EXHAUSTION)

    # 3. Default to info icon only if nothing else matched
    if not icons:
        icons.append(ICON_INFO)

    return "".join(icons)


def select_voice(message: str, requested_voice: str = None) -> str:
    """Select voice based on message content or explicit request."""
    if requested_voice:
        return requested_voice

    msg_lower = message.lower()
    if "bullish" in msg_lower:
        return VOICE_BULLISH
    if "bearish" in msg_lower:
        return VOICE_BEARISH

    return DEFAULT_VOICE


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


# --- Global State ---
app = FastAPI()

# CORS middleware for development (web-ui on port 5173)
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

active_websockets = set()
kokoro_tts: Kokoro = None


# --- WebSocket Handling ---
async def audio_websocket_handler(websocket: WebSocketServerProtocol):
    """Handles new WebSocket connections."""
    active_websockets.add(websocket)
    log_debug(f"Client connected: {websocket.remote_address}")
    try:
        await websocket.wait_closed()
    finally:
        active_websockets.remove(websocket)
        log_debug(f"Client disconnected: {websocket.remote_address}")


async def broadcast_trade_update(trade: dict):
    """Notify all WebSocket clients of trade state change."""
    if not active_websockets:
        return

    message = {
        "type": "trade_update",
        "data": {
            "id": str(trade["id"]),
            "status": trade.get("status", "open"),
            "pnl_pct": float(trade.get("option_pnl_pct", 0)) if trade.get("option_pnl_pct") else 0,
            "pnl_dollars": float(trade.get("option_pnl_dollars", 0)) if trade.get("option_pnl_dollars") else 0,
            "exit_reason": trade.get("exit_reason"),
            # Stop loss fields
            "stop_loss_pct": float(trade.get("stop_loss_pct")) if trade.get("stop_loss_pct") else None,
            "profit_target_pct": float(trade.get("profit_target_pct")) if trade.get("profit_target_pct") else None,
            "spx_stop_loss": float(trade.get("spx_stop_loss")) if trade.get("spx_stop_loss") else None,
            "spx_profit_target": float(trade.get("spx_profit_target")) if trade.get("spx_profit_target") else None,
            "option_price_stop": float(trade.get("option_price_stop")) if trade.get("option_price_stop") else None,
            "option_price_target": float(trade.get("option_price_target")) if trade.get("option_price_target") else None,
            "target_mode": trade.get("target_mode"),
            "breakeven_triggered": trade.get("breakeven_triggered", False),
        }
    }
    payload = json.dumps(message).encode("utf-8")
    await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)


async def broadcast_position_update(position: dict):
    """Notify all WebSocket clients of position P&L update."""
    if not active_websockets:
        return

    message = {
        "type": "position_update",
        "data": {
            "id": str(position["id"]),
            "current_option_price": float(position.get("current_option_price", 0)),
            "pnl_pct": float(position.get("pnl_pct", 0)),
            "pnl_dollars": float(position.get("pnl_dollars", 0)),
            "peak_pnl_pct": float(position.get("peak_pnl_pct", 0)),
            "max_drawdown_pct": float(position.get("max_drawdown_pct", 0)),
        }
    }
    payload = json.dumps(message).encode("utf-8")
    await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)


async def broadcast_price_update(ticker: str, price: float):
    """Notify all WebSocket clients of price tick."""
    if not active_websockets:
        return

    message = {
        "type": "price_update",
        "data": {
            "ticker": ticker,
            "price": float(price),
            "timestamp": datetime.now().isoformat()
        }
    }
    payload = json.dumps(message).encode("utf-8")
    await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)


async def broadcast_positions_snapshot():
    """Broadcast complete positions snapshot to all WebSocket clients.

    This is called after trades open/close to push full position data
    to the frontend, eliminating the need for polling.
    """
    if not active_websockets or not trading_engine:
        return

    try:
        # Get current SPX price
        try:
            current_price = await get_current_spx_price()
        except ValueError:
            # If we can't get current price, skip this broadcast
            return

        current_time = datetime.now(trading_engine.tz).time()

        # Get open positions
        trades = await trading_engine.get_open_trades()
        open_positions = []

        for trade in trades:
            entry_option = float(trade["entry_option_price"])
            strike = Decimal(str(trade["strike"]))
            option_type = trade["option_type"]

            trade_client = trading_engine.schwab_clients.get(trade.get("schwab_account"))
            price_updated_at = None
            quote = None

            # Get current option price
            if trade.get("price_source") == "simulated":
                current_option = entry_option
            else:
                try:
                    quote = await trading_engine._get_option_quote(
                        Decimal(str(current_price)),
                        strike,
                        option_type,
                        current_time,
                        trade.get("option_symbol"),
                        trade_client
                    )
                    current_option = float(quote.price)
                    price_updated_at = datetime.now(pytz.UTC)
                except Exception:
                    current_option = entry_option

            _, pnl_pct, pnl_dollars = calculate_pnl(entry_option, current_option, use_decimal=False)

            peak_pnl_pct = float(trade.get("peak_pnl_pct", 0) or 0)
            max_drawdown_pct = float(trade.get("max_drawdown_pct", 0) or 0)

            if pnl_pct > peak_pnl_pct:
                peak_pnl_pct = pnl_pct

            peak_pnl_dollars = (peak_pnl_pct / 100) * entry_option * 100
            max_drawdown_dollars = (max_drawdown_pct / 100) * entry_option * 100

            # Greeks
            current_delta = None
            current_iv = None
            current_gamma = None

            if trade.get("price_source") != "simulated" and quote is not None:
                current_delta = float(quote.delta) if hasattr(quote, 'delta') and quote.delta else None
                current_iv = float(quote.iv) if hasattr(quote, 'iv') and quote.iv else None
                current_gamma = float(quote.gamma) if hasattr(quote, 'gamma') and quote.gamma else None

            open_positions.append({
                "id": str(trade["id"]),
                "opened_at": trade["opened_at"].isoformat(),
                "price_updated_at": price_updated_at.isoformat() if price_updated_at else None,
                "ticker": trade.get("ticker", "SPX"),
                "schwab_account": trade.get("schwab_account", "Demo"),
                "direction": trade.get("direction", "bullish" if trade["option_type"] == "call" else "bearish"),
                "option_type": trade["option_type"],
                "strike": float(trade["strike"]),
                "entry_price": float(trade["entry_price"]),
                "entry_option_price": entry_option,
                "entry_delta": float(trade["entry_delta"]) if trade.get("entry_delta") else None,
                "entry_iv": float(trade["entry_iv"]) if trade.get("entry_iv") else None,
                "entry_gamma": float(trade["entry_gamma"]) if trade.get("entry_gamma") else None,
                "current_price": current_price,
                "current_option_price": round(current_option, 2),
                "current_delta": current_delta,
                "current_iv": current_iv,
                "current_gamma": current_gamma,
                "pnl_pct": round(pnl_pct),
                "pnl_dollars": round(pnl_dollars, 2),
                "peak_pnl_pct": round(peak_pnl_pct),
                "peak_pnl_dollars": round(peak_pnl_dollars, 2),
                "max_drawdown_pct": round(max_drawdown_pct),
                "max_drawdown_dollars": round(max_drawdown_dollars, 2),
                "profit_target": float(trade["profit_target_pct"]) if trade["profit_target_pct"] is not None else None,
                "stop_loss": float(trade["stop_loss_pct"]) if trade["stop_loss_pct"] is not None else None,
                "breakeven_triggered": trade.get("breakeven_triggered", False),
                "management_mode": trade.get("management_mode"),
                "is_live": trade.get("is_live", False),
                "tags": trade.get("tags", ""),
                "manual": trade.get("manual", False),
                "raw_confidence": int(trade.get("raw_score")) if trade.get("raw_score") is not None else None,
                "qualified_confidence": int(trade.get("qualified_score")) if trade.get("qualified_score") is not None else None,
                "qualification_details": trade.get("qualification_details"),
                "price_source": trade.get("price_source", "live"),
                "target_mode": trade.get("target_mode", "option_pct"),
                "spx_profit_target": float(trade["spx_profit_target"]) if trade.get("spx_profit_target") else None,
                "spx_stop_loss": float(trade["spx_stop_loss"]) if trade.get("spx_stop_loss") else None,
                "breakeven_mode": trade.get("breakeven_mode", "option_pct"),
                "spx_breakeven_price": float(trade["spx_breakeven_price"]) if trade.get("spx_breakeven_price") else None
            })

        # Get pending orders
        pool = await get_db_pool()
        pending_orders_raw = await pool.fetch(
            """
            SELECT * FROM trades
            WHERE status = 'pending'
            ORDER BY opened_at DESC
            """
        )

        pending_orders = []
        for order in pending_orders_raw:
            pending_orders.append({
                "id": str(order["id"]),
                "opened_at": order["opened_at"].isoformat(),
                "ticker": order.get("ticker", "SPX"),
                "direction": order.get("direction", "bullish"),
                "option_type": order.get("option_type", "call"),
                "strike": float(order["strike"]) if order.get("strike") else 0,
                "limit_price": float(order["limit_price"]) if order.get("limit_price") else 0,
                "entry_price_mode": order.get("entry_price_mode", "limit_spx"),
                "schwab_account": order.get("schwab_account", "Demo"),
                "target_mode": order.get("target_mode"),
                "spx_profit_target": float(order["spx_profit_target"]) if order.get("spx_profit_target") else None,
                "spx_stop_loss": float(order["spx_stop_loss"]) if order.get("spx_stop_loss") else None,
                "breakeven_mode": order.get("breakeven_mode"),
                "spx_breakeven_price": float(order["spx_breakeven_price"]) if order.get("spx_breakeven_price") else None,
            })

        # Get closed positions (today) with confidence data
        pt_tz = pytz.timezone("America/Los_Angeles")
        now_pt = datetime.now(pt_tz)
        today_start_pt = now_pt.replace(hour=0, minute=0, second=0, microsecond=0)
        today_start_utc = today_start_pt.astimezone(pytz.UTC)

        closed_today = await pool.fetch(
            """
            SELECT
                t.id, t.opened_at, t.closed_at, t.ticker, t.schwab_account, t.direction, t.option_type,
                t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
                t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
                t.option_pnl_pct, t.option_pnl_dollars, t.exit_reason, t.management_mode,
                t.is_live, t.tags, t.manual, t.breakeven_triggered,
                t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
                t.profit_target_pct, t.stop_loss_pct,
                t.stop_loss_option_price, t.profit_target_option_price,
                t.target_mode, t.spx_profit_target, t.spx_stop_loss, t.breakeven_mode, t.spx_breakeven_price,
                c.raw_score, c.qualified_score
            FROM trades t
            LEFT JOIN confidences c ON t.confidence_id = c.id
            WHERE t.status = 'closed'
            AND t.closed_at >= $1
            ORDER BY t.closed_at DESC
            """,
            today_start_utc
        )

        closed_positions = []
        for pos in closed_today:
            closed_positions.append({
                "id": str(pos["id"]),
                "opened_at": pos["opened_at"].isoformat(),
                "closed_at": pos["closed_at"].isoformat() if pos["closed_at"] else None,
                "ticker": pos.get("ticker", "SPX"),
                "schwab_account": pos.get("schwab_account", "Demo"),
                "direction": pos.get("direction", "bullish" if pos["option_type"] == "call" else "bearish"),
                "option_type": pos["option_type"],
                "strike": float(pos["strike"]),
                "entry_price": float(pos["entry_price"]),
                "exit_price": float(pos["exit_price"]) if pos["exit_price"] else None,
                "entry_option_price": float(pos["entry_option_price"]),
                "entry_delta": float(pos["entry_delta"]) if pos.get("entry_delta") else None,
                "entry_iv": float(pos["entry_iv"]) if pos.get("entry_iv") else None,
                "entry_gamma": float(pos["entry_gamma"]) if pos.get("entry_gamma") else None,
                "exit_option_price": float(pos["exit_option_price"]) if pos["exit_option_price"] else None,
                "exit_iv": float(pos["exit_iv"]) if pos.get("exit_iv") else None,
                "exit_gamma": float(pos["exit_gamma"]) if pos.get("exit_gamma") else None,
                "pnl_pct": round(float(pos["option_pnl_pct"])) if pos.get("option_pnl_pct") else 0,
                "pnl_dollars": round(float(pos["option_pnl_dollars"]), 2) if pos.get("option_pnl_dollars") else 0,
                "peak_pnl_pct": round(float(pos.get("peak_pnl_pct", 0) or 0)),
                "peak_pnl_dollars": round(float(pos.get("peak_pnl_dollars", 0) or 0), 2),
                "max_drawdown_pct": round(float(pos.get("max_drawdown_pct", 0) or 0)),
                "max_drawdown_dollars": round(float(pos.get("max_drawdown_dollars", 0) or 0), 2),
                "profit_target": float(pos["profit_target_pct"]) if pos.get("profit_target_pct") is not None else None,
                "stop_loss": float(pos["stop_loss_pct"]) if pos.get("stop_loss_pct") is not None else None,
                "stop_loss_option_price": float(pos["stop_loss_option_price"]) if pos.get("stop_loss_option_price") else None,
                "profit_target_option_price": float(pos["profit_target_option_price"]) if pos.get("profit_target_option_price") else None,
                "exit_reason": pos.get("exit_reason"),
                "management_mode": pos.get("management_mode"),
                "breakeven_triggered": pos.get("breakeven_triggered", False),
                "tags": pos.get("tags", ""),
                "manual": pos.get("manual", False),
                "is_live": pos.get("is_live", False),
                "raw_confidence": int(pos.get("raw_score")) if pos.get("raw_score") is not None else None,
                "qualified_confidence": int(pos.get("qualified_score")) if pos.get("qualified_score") is not None else None,
                "price_source": pos.get("price_source", "live"),
                "target_mode": pos.get("target_mode", "option_pct"),
                "spx_profit_target": float(pos["spx_profit_target"]) if pos.get("spx_profit_target") else None,
                "spx_stop_loss": float(pos["spx_stop_loss"]) if pos.get("spx_stop_loss") else None,
                "breakeven_mode": pos.get("breakeven_mode", "option_pct"),
                "spx_breakeven_price": float(pos["spx_breakeven_price"]) if pos.get("spx_breakeven_price") else None,
            })

        # Get summary
        total_pnl_pct = sum(p["pnl_pct"] for p in open_positions)
        total_pnl_dollars = sum(p["pnl_dollars"] for p in open_positions)
        total_pnl_dollars += sum(p["pnl_dollars"] for p in closed_positions)

        breakeven_count = sum(1 for p in open_positions if abs(p["pnl_pct"]) < 5)

        summary = {
            "open_count": len(open_positions),
            "closed_count": len(closed_positions),
            "total_pnl_pct": round(total_pnl_pct),
            "total_pnl_dollars": round(total_pnl_dollars, 2),
            "breakeven_count": breakeven_count
        }

        # Get ticker prices
        spx_close = await get_reference_close_price("SPX")
        mes_current = await get_ticker_price("MES1")
        mes_close = await get_reference_close_price("MES1")
        mnq_current = await get_ticker_price("MNQ1")
        mnq_close = await get_reference_close_price("MNQ1")

        ticker_prices = {
            "SPX": {
                "current": current_price,
                "reference": spx_close,
                "reference_type": "previous_close"
            },
            "MES1": {
                "current": mes_current,
                "reference": mes_close,
                "reference_type": "previous_close"
            },
            "MNQ1": {
                "current": mnq_current,
                "reference": mnq_close,
                "reference_type": "previous_close"
            }
        }

        # Broadcast the complete snapshot
        message = {
            "type": "positions_snapshot",
            "data": {
                "open_positions": open_positions,
                "closed_positions": closed_positions,
                "pending_orders": pending_orders,
                "summary": summary,
                "current_price": current_price,
                "ticker_prices": ticker_prices,
                "timestamp": datetime.now(pytz.UTC).isoformat()
            }
        }

        payload = json.dumps(message).encode("utf-8")
        await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)

    except Exception as e:
        log_error(f"Failed to broadcast positions snapshot: {e}")


async def broadcast_alert_update(alert: dict):
    """Notify all WebSocket clients of new alert."""
    if not active_websockets:
        return

    message = {
        "type": "alert",
        "data": {
            "id": str(alert.get("id")),
            "ticker": alert.get("ticker"),
            "source": alert.get("source"),
            "message": alert.get("message"),
            "direction": alert.get("direction"),
            "confidence": alert.get("confidence"),
            "price": float(alert.get("price")) if alert.get("price") else None,
            "alert_type": alert.get("alert_type", "signal"),
            "icons": alert.get("icons", "ℹ️"),
            "timestamp": alert.get("timestamp", datetime.now()).isoformat(),
            # Include confidence scoring fields for trade alerts
            "raw_score": alert.get("raw_score"),
            "qualified_score": alert.get("qualified_score"),
            "qualification_details": alert.get("qualification_details"),
            "has_trade": alert.get("traded", False)  # Map 'traded' to 'has_trade'
        }
    }
    payload = json.dumps(message).encode("utf-8")
    await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)


async def broadcast_error(error_message: str):
    """Notify all WebSocket clients of server error."""
    if not active_websockets:
        return

    message = {
        "type": "error",
        "data": {
            "message": error_message,
            "timestamp": datetime.now().isoformat()
        }
    }
    payload = json.dumps(message).encode("utf-8")
    await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)


async def broadcast_gap_detected(gap_data: dict):
    """Notify all WebSocket clients of gap detection."""
    if not active_websockets:
        return

    message = {
        "type": "gap_detected",
        "data": gap_data
    }
    payload = json.dumps(message).encode("utf-8")
    await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)


async def broadcast_conditions_update(conditions_data: dict):
    """Notify all WebSocket clients of market conditions update."""
    if not active_websockets:
        return

    message = {
        "type": "conditions_update",
        "data": conditions_data
    }
    payload = json.dumps(message).encode("utf-8")
    await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)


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
    asyncio.create_task(process_and_broadcast_alert(message, voice, icons))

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
    parsed = parse_level_alert(message, config.get("level_names", DEFAULT_LEVEL_NAMES))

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

    if not parsed.get("price"):
        parsed["price"] = extract_price_from_message(message)

    requested_voice = payload.get("voice")
    voice = select_voice(message, requested_voice)
    icons = select_icons(message)

    log_info(f"Alert Received: {message}", icons)

    # Broadcast TTS
    asyncio.create_task(process_and_broadcast_alert(message, voice, icons))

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
        "icons": icons
    }

    # Store alert if trading engine is available
    alert_id = None
    if trading_engine:
        try:
            # Only process as trade signal if it has confidence (i.e., reversal signals)
            # Informational alerts (Golden Cross, etc.) have no confidence and are stored to level_alerts
            if parsed.get("direction") and parsed.get("price") and parsed.get("confidence") is not None:
                trade_result = await trading_engine.process_signal(alert, require_approval=require_approval_enabled)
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
        await broadcast_positions_snapshot()

        msg = await trading_engine.format_trade_open_for_tts(trade)
        asyncio.create_task(process_and_broadcast_alert(msg, voice, "🎯"))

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
        await broadcast_positions_snapshot()

        # Announce pending order via TTS
        direction = trade.get("direction", "bullish")
        ticker = trade.get("ticker", "SPX")
        limit_price = float(trade.get("limit_price", 0))
        option_type = "call" if direction == "bullish" else "put"
        msg = f"Pending {ticker} {option_type} order at {limit_price:.2f}. Requires approval."
        asyncio.create_task(process_and_broadcast_alert(msg, voice, "⏳"))
        log_info(f"Pending order created (require approval): {trade_result.get('trade_id')}", "⏳")

    if trade_result.get("action") == "opened":
        log_info(f"Trade opened: {trade_result.get('trade_id')}", "🎯")
    elif DEBUG:
        log_debug(f"Trade skipped: {trade_result.get('reason')}")

    return {"status": "ok", "parsed": parsed, "trade": trade_result}

# --- Core TTS Streaming Logic ---
async def process_and_broadcast_alert(alert_text: str, voice: str = DEFAULT_VOICE, icons: str = ICON_INFO):
    """
    Generates full WAV audio (using soundfile) and broadcasts it.
    """
    if not kokoro_tts:
        log_info("Model not loaded. Cannot generate audio.", "⚠️")
        return

    # Normalize for TTS pronunciation
    phrase_to_synthesize = normalize_for_speech(alert_text)

    try:
        full_audio_samples = []
        log_debug(f"Normalized text: {phrase_to_synthesize}")

        audio_stream = kokoro_tts.create_stream(
            phrase_to_synthesize,
            voice=voice,
            speed=1.0
        )
        async for samples, sr in audio_stream:
            full_audio_samples.append(samples)

        if not full_audio_samples:
            log_info("TTS stream yielded no samples.", "⚠️")
            return

        log_debug(f"Collected {len(full_audio_samples)} audio chunks")

        final_audio_samples = np.concatenate(full_audio_samples)

        wav_io = io.BytesIO()
        sf.write(wav_io, final_audio_samples, SAMPLE_RATE, format='WAV')
        wav_io.seek(0)
        audio_bytes = wav_io.getvalue()

        log_debug(f"WAV buffer generated: {len(audio_bytes)} bytes")

    except Exception as e:
        log_error(f"CRITICAL ERROR in TTS Generation: {e}")
        traceback.print_exc()
        return

    # CREATE HEADER AND FINAL PAYLOAD
    text_header = json.dumps({"text": alert_text, "format": "WAV", "voice": voice}).encode("utf-8")
    header_payload = struct.pack('>I', len(text_header)) + text_header
    final_payload_to_send = header_payload + audio_bytes

    # STREAM TO ALL ACTIVE CLIENTS
    if not active_websockets:
        log_info("No clients connected to receive audio.", "⚠️")
        return

    broadcast_tasks = [ws.send(final_payload_to_send) for ws in active_websockets]
    await asyncio.gather(*broadcast_tasks, return_exceptions=True)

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
                        asyncio.create_task(process_and_broadcast_alert(msg, voice, "⚠️"))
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
                                asyncio.create_task(process_and_broadcast_alert(msg, voice, "⚠️"))
                                last_schwab_error_time = current_time
                                log_warning("Schwab token expired - voice alert sent")

            except Exception as e:
                current_time = datetime.utcnow()
                if last_schwab_error_time is None or (current_time - last_schwab_error_time).total_seconds() > 55:
                    msg = "Warning: Schwab authentication has failed. Please re-authenticate to continue trading."
                    voice = select_voice(msg)
                    asyncio.create_task(process_and_broadcast_alert(msg, voice, "⚠️"))
                    last_schwab_error_time = current_time
                    log_warning(f"Schwab auth check failed: {e}")

        except Exception as e:
            log_error(f"Schwab monitor error: {e}")

app.include_router(schwab_router)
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

@app.get("/status", tags=["System"])
async def status():
    """Get the current service status and health information."""
    result = {
        "status": "running",
        "tts_available": kokoro_tts is not None,
        "database_connected": db_pool is not None,
        "trading_enabled": trading_engine.is_trading_enabled() if trading_engine else False,
        "connected_clients": len(active_websockets),
    }

    # Add mock time info if enabled
    if trading_engine and trading_engine.config.get("mock_rth_start_time"):
        mock_time = trading_engine._now()
        result["mock_time_enabled"] = True
        # Format as "HH:MM PST" (America/Los_Angeles = PST/PDT)
        result["mock_time"] = mock_time.strftime("%H:%M PST")
    else:
        result["mock_time_enabled"] = False

    # Add active gap info if available
    if db_pool:
        active_gaps = await db_pool.fetch("""
            SELECT ticker, distance, direction, fill_price, created_at
            FROM gaps
            WHERE filled_at IS NULL
            ORDER BY created_at DESC
        """)

        if active_gaps:
            gaps_list = []
            for gap in active_gaps:
                gaps_list.append({
                    "ticker": gap["ticker"],
                    "distance": float(gap["distance"]),
                    "direction": gap["direction"],
                    "fill_price": float(gap["fill_price"]),
                    "created_at": gap["created_at"].isoformat()
                })
            result["gaps"] = gaps_list
        else:
            result["gaps"] = []
    else:
        result["gaps"] = []

    return result


@app.get("/settings/require-approval", tags=["Settings"])
async def get_require_approval():
    """Get the current state of the require approval setting."""
    global require_approval_enabled
    return {"require_approval": require_approval_enabled}


@app.patch("/settings/require-approval", tags=["Settings"])
async def set_require_approval(request: Request):
    """Toggle the require approval setting."""
    global require_approval_enabled
    data = await request.json()
    require_approval_enabled = data.get("enabled", False)
    log_info(f"Require approval setting changed to: {require_approval_enabled}", "⚙️")
    return {"require_approval": require_approval_enabled}


@app.get("/trades", tags=["Trading"])
async def get_trades():
    """Get open trades."""
    if not trading_engine:
        return {"error": "Trading not initialized"}
    trades = await trading_engine.get_open_trades()
    return {"open_trades": [dict(t) for t in trades], "count": len(trades)}


@app.get("/trades/pending", tags=["Trading"])
async def get_pending_trades():
    """Get pending limit orders."""
    if not trading_engine:
        return {"error": "Trading not initialized"}

    pending = await trading_engine.db.fetch("""
        SELECT
            t.*,
            c.raw_score,
            c.qualified_score,
            c.qualification_details
        FROM trades t
        LEFT JOIN confidences c ON t.confidence_id = c.id
        WHERE t.status = 'pending'
        ORDER BY t.opened_at DESC
    """)

    return {"pending_trades": [dict(t) for t in pending], "count": len(pending)}


@app.post("/trades/{trade_id}/cancel", tags=["Trading"])
async def cancel_pending_trade(trade_id: str):
    """Cancel a pending limit order."""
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

    # Update status to cancelled
    await db_pool.execute(
        """
        UPDATE trades
        SET status = 'cancelled', closed_at = NOW()
        WHERE id = $1
        """,
        trade_uuid
    )

    log_info(f"🚫 Cancelled pending {trade['direction']} order at ${float(trade['limit_price']):.2f}")

    return {"status": "ok", "message": "Pending order cancelled"}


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
    await broadcast_positions_snapshot()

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
            # Replace newlines (both actual and literal \n) with <br/> and escape special Mermaid characters
            label = (node["label"]
                .replace('\\n', '<br/>')  # Replace literal \n strings first
                .replace('\n', '<br/>')   # Replace actual newline characters
                .replace('"', '\\"')
                .replace('[', '&#91;')
                .replace(']', '&#93;')
                .replace('(', '&#40;')
                .replace(')', '&#41;')
                .replace('{', '&#123;')
                .replace('}', '&#125;')
            )

            # Choose node shape based on type
            if node["type"] == "start" or node["type"] == "end":
                shape = f"([{label}])"
            elif node["type"] == "decision":
                shape = f"{{{{{label}}}}}"
            elif node["type"] == "blocker":
                shape = f"[/{label}/]"
            else:  # process
                shape = f"[{label}]"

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
            # Replace newlines (both actual and literal \n) with <br/> and escape special Mermaid characters
            label = (node["label"]
                .replace('\\n', '<br/>')  # Replace literal \n strings first
                .replace('\n', '<br/>')   # Replace actual newline characters
                .replace('"', '\\"')
                .replace('[', '&#91;')
                .replace(']', '&#93;')
                .replace('(', '&#40;')
                .replace(')', '&#41;')
                .replace('{', '&#123;')
                .replace('}', '&#125;')
            )

            # Choose node shape based on type
            if node["type"] == "start" or node["type"] == "end":
                shape = f"([{label}])"
            elif node["type"] == "decision":
                shape = f"{{{{{label}}}}}"
            elif node["type"] == "blocker":
                shape = f"[/{label}/]"
            else:  # process
                shape = f"[{label}]"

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


@app.get("/alerts", tags=["Alerts"])
async def get_alerts(
    limit: int = 100,
    offset: int = 0,
    alert_type: str = "trade",
    start_date: str = None,
    end_date: str = None
):
    """
    Get recent alerts with optional filtering.

    Args:
        limit: Maximum number of alerts to return (default 100)
        offset: Number of alerts to skip (default 0)
        alert_type: Type of alerts to return - "trade" or "level" (default "trade")
        start_date: Filter alerts from this date (YYYY-MM-DD) in PT timezone
        end_date: Filter alerts to this date (YYYY-MM-DD) in PT timezone
    """
    await get_db_pool()

    # Build WHERE clause conditions
    where_conditions = []
    params = []
    param_idx = 1

    if start_date:
        from datetime import datetime
        where_conditions.append(f"DATE(a.created_at AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}")
        params.append(datetime.strptime(start_date, "%Y-%m-%d").date())
        param_idx += 1

    if end_date:
        from datetime import datetime
        where_conditions.append(f"DATE(a.created_at AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}")
        params.append(datetime.strptime(end_date, "%Y-%m-%d").date())
        param_idx += 1

    where_clause = f"WHERE {' AND '.join(where_conditions)}" if where_conditions else ""

    if alert_type == "level":
        # Query level_alerts (informational proximity alerts)
        query = f"""
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.level_name,
                a.level_price,
                a.current_price,
                a.distance,
                a.proximity_type,
                a.message,
                a.icons
            FROM level_alerts a
            {where_clause}
            ORDER BY a.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """
    else:
        # Query trade_alerts (actionable signals) with confidence details
        query = f"""
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.direction,
                a.confidence as raw_confidence,
                a.price,
                a.message,
                a.icons,
                a.traded,
                c.raw_score,
                c.qualified_score,
                c.qualification_details,
                a.confidence_id
            FROM trade_alerts a
            LEFT JOIN confidences c ON a.confidence_id = c.id
            {where_clause}
            ORDER BY a.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """

    params.extend([limit, offset])

    alerts = await db_pool.fetch(query, *params)

    # Format response, mapping database field names to frontend expectations
    result = []
    for alert in alerts:
        alert_dict = dict(alert)
        # Map 'traded' to 'has_trade' for frontend compatibility
        if 'traded' in alert_dict:
            alert_dict['has_trade'] = alert_dict.pop('traded')
        # Add alert_type field to identify the type of alert
        alert_dict['alert_type'] = alert_type
        result.append(alert_dict)

    return result


@app.get("/alerts/indicator-versions", tags=["Alerts"])
async def get_indicator_versions(source: str = "reversals"):
    """
    Get unique indicator versions for a given source.

    Args:
        source: Alert source to filter by (default 'reversals')

    Returns:
        List of objects with version, settings, and count
    """
    await get_db_pool()

    query = """
        SELECT
            indicator_version,
            indicator_settings,
            COUNT(*) as count
        FROM alerts
        WHERE source = $1 AND indicator_version IS NOT NULL
        GROUP BY indicator_version, indicator_settings
        ORDER BY indicator_version DESC
    """

    versions = await db_pool.fetch(query, source)
    return [dict(v) for v in versions]


@app.get("/signals/skipped", tags=["Signals"])
async def get_skipped_signals(limit: int = 100, offset: int = 0):
    """
    Get signals that were skipped by signal qualification.

    Returns alerts with confidence records where action = 'skip',
    including the full qualification details showing why they were skipped.

    Args:
        limit: Maximum number of signals to return (default 100)
        offset: Number of signals to skip (default 0)

    Returns:
        List of skipped signals with qualification details
    """
    await get_db_pool()

    query = """
        SELECT
            a.id,
            a.timestamp,
            a.ticker,
            a.source,
            a.message,
            a.direction,
            a.price,
            a.alert_type,
            c.raw_score,
            c.qualified_score,
            c.qualification_details,
            c.created_at as qualification_timestamp
        FROM alerts a
        INNER JOIN confidences c ON a.confidence_id = c.id
        WHERE c.qualification_details->>'action' = 'skip'
        ORDER BY a.timestamp DESC
        LIMIT $1 OFFSET $2
    """

    skipped = await db_pool.fetch(query, limit, offset)

    return {
        "skipped_signals": [dict(s) for s in skipped],
        "count": len(skipped)
    }


@app.get("/levels/current", tags=["Levels & Zones"])
async def get_current_levels(ticker: str = "SPX"):
    """
    Get the most recent value for each level for a given ticker.
    Returns one row per level name with the latest timestamp.
    """
    await get_db_pool()

    # Strip "!" from ticker for consistent storage
    ticker = ticker.replace("!", "")

    query = """
        SELECT DISTINCT ON (name)
            name,
            display_name,
            price,
            source,
            timestamp
        FROM levels
        WHERE ticker = $1
        ORDER BY name, timestamp DESC
    """
    levels = await db_pool.fetch(query, ticker)

    # Add icons based on level name/source
    result = []
    for level in levels:
        level_dict = dict(level)
        # Determine icon based on source and name
        if level_dict["source"] == "MA":
            level_dict["icons"] = "📈"
        elif level_dict["source"] in ["RVW", "DVW"] or "vwap" in level_dict["name"].lower():
            level_dict["icons"] = "〰️"
        elif level_dict["source"] in ["KDL", "MPL"]:
            level_dict["icons"] = "📏"
        else:
            level_dict["icons"] = "📊"
        result.append(level_dict)

    return result


@app.get("/zones/current", tags=["Levels & Zones"])
async def get_current_zones(
    ticker: str = "SPX",
    start_date: str = None,
    end_date: str = None
):
    """
    Get zones for a given ticker that haven't been invalidated.
    Optionally filter by date range in PT timezone.
    """
    await get_db_pool()

    # Strip "!" from ticker for consistent storage
    ticker = ticker.replace("!", "")

    # Build WHERE clause
    where_conditions = ["ticker = $1", "invalidated_at IS NULL"]
    params = [ticker]
    param_idx = 2

    if start_date:
        from datetime import datetime
        where_conditions.append(f"DATE(timestamp AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}")
        params.append(datetime.strptime(start_date, "%Y-%m-%d").date())
        param_idx += 1

    if end_date:
        from datetime import datetime
        where_conditions.append(f"DATE(timestamp AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}")
        params.append(datetime.strptime(end_date, "%Y-%m-%d").date())
        param_idx += 1

    where_clause = " AND ".join(where_conditions)

    query = f"""
        SELECT
            name as zone_type,
            name as direction,
            top_price as top,
            bottom_price as bottom,
            timestamp,
            'zones' as source
        FROM zones
        WHERE {where_clause}
        ORDER BY timestamp DESC
    """
    zones = await db_pool.fetch(query, *params)
    return [dict(z) for z in zones]


@app.get("/conditions/current", tags=["Conditions"])
async def get_conditions(ticker: str = "SPX", limit: int = 100):
    """
    Get market conditions for a given ticker.
    Returns most recent conditions, ordered by timestamp descending.
    """
    await get_db_pool()

    # Strip "!" from ticker for consistent storage
    ticker = ticker.replace("!", "")

    query = """
        SELECT
            id,
            ticker,
            timestamp,
            opinion_score,
            overextension,
            momentum_state,
            volatility_percentile,
            price_deviation,
            volume_surge,
            price_structure,
            time_multiplier,
            session_progress,
            source,
            version
        FROM market_conditions
        WHERE ticker = $1
        ORDER BY timestamp DESC
        LIMIT $2
    """
    conditions = await db_pool.fetch(query, ticker, limit)
    return [dict(c) for c in conditions]


@app.get("/conditions/criteria", tags=["Conditions"])
async def get_conditions_criteria():
    """
    Get the "good for trading" criteria from signal_qualification config.
    Single source of truth for condition thresholds used in qualification logic.
    """
    qual_config = config.get("signal_qualification", {})
    conditions_config = qual_config.get("conditions", {})

    return {
        "volatility": {
            "min_percentile": conditions_config.get("min_volatility_percentile", 25),
            "excellent_threshold": 60  # Hardcoded in comments/docs as "excellent"
        },
        "overextension": {
            "high_threshold": 1.5,    # From overextension_boost.high
            "extreme_threshold": 2.0   # From overextension_boost.extreme
        },
        "opinion_score": {
            "prime_threshold": 8.0,       # From opinion_boost.prime
            "developing_threshold": 6.0,  # From opinion_boost.developing
            "weak_threshold": 4.0         # From opinion_boost.weak
        },
        "price_deviation": {
            "significant_threshold": 1.5  # Referenced in tooltips as "significant"
        }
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
    asyncio.create_task(process_and_broadcast_alert(msg, voice, "🎯"))

    return {
        "status": "opened",
        "trade_id": str(trade["id"]),
        "alert_id": alert_id,
        "direction": alert["direction"],
        "strike": float(trade["strike"]),
        "entry_option_price": float(trade["entry_option_price"])
    }


@app.get("/options/quotes", tags=["Options"])
async def get_option_quotes(ticker: str = "SPX", price: float = None, direction: str = "bullish"):
    """
    Get option quotes for ATM and ±2 strikes.

    Returns cached quotes updated every 30s by background scheduler.
    """
    global option_quotes_cache

    # Strip "!" from ticker for consistent storage
    ticker = ticker.replace("!", "")

    try:
        # Return cached data
        cache_data = option_quotes_cache.get(ticker, {}).get(direction, {})

        if not cache_data or not cache_data.get("strikes"):
            return {
                "error": "No cached quotes available",
                "ticker": ticker,
                "direction": direction,
                "strikes": []
            }

        return {
            "ticker": ticker,
            "underlying_price": cache_data.get("underlying_price"),
            "direction": direction,
            "contract_type": "CALL" if direction == "bullish" else "PUT",
            "atm_strike": cache_data.get("atm_strike"),
            "strikes": cache_data.get("strikes", []),
            "last_update": cache_data.get("last_update").isoformat() if cache_data.get("last_update") else None
        }

    except Exception as e:
        log_error(f"Failed to get option quotes from cache: {e}")
        return {"error": str(e)}


@app.get("/accounts", tags=["Accounts"])
async def get_accounts():
    """
    Get list of available trading accounts.

    Returns:
        {
            "accounts": [
                {
                    "name": "Demo",
                    "type": "demo",
                    "default_ticker": "SPX",
                    "enabled": true,
                    "is_demo": true,
                    "can_place_orders": false
                },
                ...
            ],
            "active_account": "Demo"
        }
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    return {
        "accounts": trading_engine.trading_config.list_accounts(),
        "active_account": trading_engine.trading_config.active_account_name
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
        asyncio.create_task(process_and_broadcast_alert(msg, voice, "⏳"))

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
    asyncio.create_task(process_and_broadcast_alert(msg, voice, "🎯"))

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
        await broadcast_positions_snapshot()

        # Announce via TTS
        msg = await trading_engine.format_trade_open_for_tts(trade)
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(msg, voice, "🎯"))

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

@app.patch("/trades/{trade_id}/stop-loss", tags=["Trading"])
async def update_trade_stop_loss(trade_id: str, request: Request):
    """
    Update stop loss for an open trade.

    Body: {"stop_loss_pct": 35}
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid trade_id format"}

    data = await request.json()
    new_stop_loss = data.get("stop_loss_pct")

    if new_stop_loss is None:
        return {"error": "stop_loss_pct is required"}

    # Validate stop loss is reasonable (between 5% and 100%)
    try:
        new_stop_loss = float(new_stop_loss)
        if new_stop_loss < 5 or new_stop_loss > 100:
            return {"error": "stop_loss_pct must be between 5 and 100"}
    except (ValueError, TypeError):
        return {"error": "stop_loss_pct must be a number"}

    # Check trade exists and is open
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "open":
        return {"error": "Trade is not open", "status": trade["status"]}

    # Update stop loss and clear breakeven flag (manual adjustment overrides BE)
    await db_pool.execute(
        "UPDATE trades SET stop_loss_pct = $1, breakeven_triggered = false WHERE id = $2",
        new_stop_loss, trade_uuid
    )

    log_info(f"Trade {trade_id} stop loss changed to {new_stop_loss}% (BE cleared)", "⚙️")

    # Fetch updated trade and broadcast to WebSocket clients
    updated_trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )
    await broadcast_trade_update(dict(updated_trade))

    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous_stop_loss": float(trade.get("stop_loss_pct")) if trade.get("stop_loss_pct") else None,
        "new_stop_loss": new_stop_loss
    }

@app.patch("/trades/{trade_id}/profit-target", tags=["Trading"])
async def update_trade_profit_target(trade_id: str, request: Request):
    """
    Update profit target for an open trade.

    Body: {"profit_target_pct": 50} or {"profit_target_pct": null} to remove target
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid trade_id format"}

    data = await request.json()
    new_target = data.get("profit_target_pct")

    # Allow null to remove target
    if new_target is not None:
        try:
            new_target = float(new_target)
            if new_target < 10 or new_target > 500:
                return {"error": "profit_target_pct must be between 10 and 500 or null"}
        except (ValueError, TypeError):
            return {"error": "profit_target_pct must be a number or null"}

    # Check trade exists and is open
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "open":
        return {"error": "Trade is not open", "status": trade["status"]}

    # Update profit target
    await db_pool.execute(
        "UPDATE trades SET profit_target_pct = $1 WHERE id = $2",
        new_target, trade_uuid
    )

    target_str = f"{new_target}%" if new_target is not None else "None"
    log_info(f"Trade {trade_id} profit target changed to {target_str}", "⚙️")

    # Fetch updated trade and broadcast to WebSocket clients
    updated_trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )
    await broadcast_trade_update(dict(updated_trade))

    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous_target": float(trade.get("profit_target_pct")) if trade.get("profit_target_pct") else None,
        "new_target": new_target
    }

@app.patch("/trades/{trade_id}/spx-profit-target", tags=["Trading"])
async def update_spx_profit_target(trade_id: str, request: Request):
    """
    Update SPX profit target for an open trade.

    Body: {"spx_profit_target": 6050.0} or {"spx_profit_target": null} to remove target (runner mode)
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid trade_id format"}

    data = await request.json()
    new_target = data.get("spx_profit_target")

    # Check trade exists and is open
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "open":
        return {"error": "Trade is not open", "status": trade["status"]}

    if trade.get("target_mode") != "spx_price":
        return {"error": "Trade not in SPX price mode", "current_mode": trade.get("target_mode")}

    # Validate target makes sense for direction
    if new_target is not None:
        try:
            new_target = float(new_target)
            current_price = float(trade["entry_price"])
            option_type = trade["option_type"]

            if option_type == "call":
                if new_target <= current_price:
                    return {"error": "For calls, spx_profit_target must be above entry price"}
            else:
                if new_target >= current_price:
                    return {"error": "For puts, spx_profit_target must be below entry price"}
        except (ValueError, TypeError):
            return {"error": "spx_profit_target must be a number or null"}

    # Update profit target
    await db_pool.execute(
        "UPDATE trades SET spx_profit_target = $1 WHERE id = $2",
        Decimal(str(new_target)) if new_target is not None else None,
        trade_uuid
    )

    target_str = f"${new_target:.2f}" if new_target is not None else "runner"
    log_info(f"Trade {trade_id} SPX profit target changed to {target_str}", "⚙️")

    # Fetch updated trade and broadcast to WebSocket clients
    updated_trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )
    await broadcast_trade_update(dict(updated_trade))

    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous_target": float(trade["spx_profit_target"]) if trade.get("spx_profit_target") else None,
        "new_target": new_target
    }

@app.patch("/trades/{trade_id}/spx-stop-loss", tags=["Trading"])
async def update_spx_stop_loss(trade_id: str, request: Request):
    """
    Update SPX stop loss for an open trade.

    Body: {"spx_stop_loss": 6020.0}
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid trade_id format"}

    data = await request.json()
    new_stop = data.get("spx_stop_loss")

    if new_stop is None:
        return {"error": "spx_stop_loss is required"}

    # Check trade exists and is open
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "open":
        return {"error": "Trade is not open", "status": trade["status"]}

    if trade.get("target_mode") != "spx_price":
        return {"error": "Trade not in SPX price mode", "current_mode": trade.get("target_mode")}

    # Validate stop makes sense for direction
    try:
        new_stop = float(new_stop)
        current_price = float(trade["entry_price"])
        option_type = trade["option_type"]

        if option_type == "call":
            if new_stop >= current_price:
                return {"error": "For calls, spx_stop_loss must be below entry price"}
        else:
            if new_stop <= current_price:
                return {"error": "For puts, spx_stop_loss must be above entry price"}
    except (ValueError, TypeError):
        return {"error": "spx_stop_loss must be a number"}

    # Update stop loss and clear breakeven flag (manual adjustment overrides BE)
    await db_pool.execute(
        "UPDATE trades SET spx_stop_loss = $1, breakeven_triggered = false WHERE id = $2",
        Decimal(str(new_stop)), trade_uuid
    )

    log_info(f"Trade {trade_id} SPX stop loss changed to ${new_stop:.2f} (BE cleared)", "⚙️")

    # Fetch updated trade and broadcast to WebSocket clients
    updated_trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )
    await broadcast_trade_update(dict(updated_trade))

    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous_stop": float(trade["spx_stop_loss"]) if trade.get("spx_stop_loss") else None,
        "new_stop": new_stop
    }


@app.patch("/trades/{trade_id}/option-price-stop", tags=["Trading"])
async def update_option_price_stop(trade_id: str, request: Request):
    """
    Update stop loss to a specific option price.

    Body: {"stop_loss_option_price": 6.20} or {"stop_loss_option_price": null} to clear
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid trade_id format"}

    data = await request.json()
    new_stop = data.get("stop_loss_option_price")

    # Check trade exists and is open
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "open":
        return {"error": "Trade is not open", "status": trade["status"]}

    # Validate stop if not null
    if new_stop is not None:
        try:
            new_stop = float(new_stop)
            if new_stop <= 0:
                return {"error": "stop_loss_option_price must be positive"}
        except (ValueError, TypeError):
            return {"error": "stop_loss_option_price must be a number"}

    # Update stop loss and clear other stop types and breakeven flag
    await db_pool.execute("""
        UPDATE trades SET
            stop_loss_option_price = $1,
            stop_loss_pct = NULL,
            spx_stop_loss = NULL,
            breakeven_triggered = false
        WHERE id = $2
    """, Decimal(str(new_stop)) if new_stop is not None else None, trade_uuid)

    if new_stop is not None:
        log_info(f"Trade {trade_id} option stop set to ${new_stop:.2f} (BE cleared, other stops cleared)", "⚙️")
    else:
        log_info(f"Trade {trade_id} option stop cleared", "⚙️")

    # Fetch updated trade and broadcast to WebSocket clients
    updated_trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )
    await broadcast_trade_update(dict(updated_trade))

    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous_stop": float(trade["stop_loss_option_price"]) if trade.get("stop_loss_option_price") else None,
        "new_stop": new_stop
    }


@app.patch("/trades/{trade_id}/option-price-target", tags=["Trading"])
async def update_option_price_target(trade_id: str, request: Request):
    """
    Update profit target to a specific option price.

    Body: {"profit_target_option_price": 12.50} or {"profit_target_option_price": null} to clear
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    try:
        trade_uuid = UUID(trade_id)
    except ValueError:
        return {"error": "Invalid trade_id format"}

    data = await request.json()
    new_target = data.get("profit_target_option_price")

    # Check trade exists and is open
    trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )

    if not trade:
        return {"error": "Trade not found"}

    if trade["status"] != "open":
        return {"error": "Trade is not open", "status": trade["status"]}

    # Validate target if not null
    if new_target is not None:
        try:
            new_target = float(new_target)
            if new_target <= 0:
                return {"error": "profit_target_option_price must be positive"}
        except (ValueError, TypeError):
            return {"error": "profit_target_option_price must be a number"}

    # Update target and clear other target types
    await db_pool.execute("""
        UPDATE trades SET
            profit_target_option_price = $1,
            profit_target_pct = NULL,
            spx_profit_target = NULL
        WHERE id = $2
    """, Decimal(str(new_target)) if new_target is not None else None, trade_uuid)

    if new_target is not None:
        log_info(f"Trade {trade_id} option target set to ${new_target:.2f} (other targets cleared)", "⚙️")
    else:
        log_info(f"Trade {trade_id} option target cleared", "⚙️")

    # Fetch updated trade and broadcast to WebSocket clients
    updated_trade = await db_pool.fetchrow(
        "SELECT * FROM trades WHERE id = $1",
        trade_uuid
    )
    await broadcast_trade_update(dict(updated_trade))

    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous_target": float(trade["profit_target_option_price"]) if trade.get("profit_target_option_price") else None,
        "new_target": new_target
    }


async def get_current_spx_price() -> float:
    """Get most recent SPX price from underlying_prices or option_quotes tables."""
    # Query both tables and get the most recent price
    result = await db_pool.fetchrow("""
        WITH latest_underlying AS (
            SELECT price, timestamp, 'underlying_prices' as source
            FROM underlying_prices
            WHERE ticker = 'SPX'
            ORDER BY timestamp DESC
            LIMIT 1
        ),
        latest_option AS (
            SELECT underlying_price as price, timestamp, 'option_quotes' as source
            FROM option_quotes
            WHERE symbol LIKE 'SPX%' OR symbol LIKE '$SPX%'
            ORDER BY timestamp DESC
            LIMIT 1
        )
        SELECT price, timestamp, source
        FROM (
            SELECT * FROM latest_underlying
            UNION ALL
            SELECT * FROM latest_option
        ) combined
        ORDER BY timestamp DESC
        LIMIT 1
    """)

    if result:
        return float(result["price"])

    # Final fallback to Schwab API if no database data
    if trading_engine and trading_engine.schwab_clients:
        schwab_client = next(iter(trading_engine.schwab_clients.values()))
        try:
            return schwab_client.get_underlying_price("$SPX")
        except Exception as e:
            log_error(f"Failed to get underlying price from Schwab: {e}")

    raise ValueError("No SPX price data available")

def get_spx_open_price() -> Optional[float]:
    """
    Get SPX opening price for today (cached, fetched only once per day).
    Returns None if unavailable.
    """
    global spx_open_price_cache, spx_open_price_date, spx_open_price_timestamp

    today = datetime.now().date()

    # Return cached value if it's from today
    if spx_open_price_cache is not None and spx_open_price_date == today:
        return spx_open_price_cache

    # Fetch new opening price
    if trading_engine and trading_engine.schwab_clients:
        schwab_client = next(iter(trading_engine.schwab_clients.values()))
        try:
            open_price = schwab_client.get_underlying_open_price("$SPX")
            if open_price:
                spx_open_price_cache = open_price
                spx_open_price_date = today
                spx_open_price_timestamp = datetime.now(pytz.UTC)
                log_info(f"Fetched SPX opening price: ${open_price:.2f}")
                return open_price
        except Exception as e:
            log_warning(f"Failed to get SPX opening price: {e}")

    return None

async def get_reference_close_price(ticker: str) -> Optional[float]:
    """
    Get most recent previous RTH close price for a ticker from levels table.
    Uses CAG/KDL sources (Close and Gaps / Key Daily Levels indicators).
    - SPX uses 'prior_close' (from CAG indicator)
    - MES/MNQ use 'prior_rth_close' (from KDL indicator)
    Used for daily % calculation in header.
    """
    # Strip "!" from ticker to match database storage
    ticker_clean = ticker.replace("!", "")

    # Determine level name based on ticker
    level_name = "prior_close" if ticker_clean == "SPX" else "prior_rth_close"

    result = await db_pool.fetchrow("""
        SELECT price
        FROM levels
        WHERE ticker = $1 AND name = $2
        ORDER BY timestamp DESC
        LIMIT 1
    """, ticker_clean, level_name)

    if result:
        return float(result["price"])
    return None

async def get_ticker_price(ticker: str) -> Optional[float]:
    """Get most recent price for any ticker from underlying_prices."""
    # Strip "!" from ticker for consistent storage
    ticker_clean = ticker.replace("!", "")

    result = await db_pool.fetchrow("""
        SELECT price
        FROM underlying_prices
        WHERE ticker = $1
        ORDER BY timestamp DESC
        LIMIT 1
    """, ticker_clean)

    if result:
        return float(result["price"])
    return None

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
        current_price = Decimal(str(await get_current_spx_price()))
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
    await broadcast_positions_snapshot()

    # Announce via TTS
    msg = trading_engine.format_trade_close_for_tts(closed)
    voice = select_voice(msg)
    asyncio.create_task(process_and_broadcast_alert(msg, voice, select_icons(msg)))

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
        current_price = Decimal(str(await get_current_spx_price()))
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
        asyncio.create_task(process_and_broadcast_alert(msg, voice, select_icons(msg)))

    # Broadcast complete positions snapshot after all trades closed
    await broadcast_positions_snapshot()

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
            price = await get_current_spx_price()
        except ValueError:
            return {"error": "No price available"}

    closed = await trading_engine.close_all_eod(price)
    report = await trading_engine.generate_daily_report()

    # Announce report via TTS
    if trading_engine.config.get("announce_report", True):
        tts_text = trading_engine.format_report_for_tts(report)
        notify(tts_text)

    return {"closed": len(closed), "report": report}


@app.get("/positions/open", tags=["Positions"])
async def get_open_positions():
    """Get open positions with current P&L."""
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading not initialized"}

    # Get current SPX price from Schwab (live data, not stale price_snapshots)
    try:
        current_price = await get_current_spx_price()
    except ValueError as e:
        return {"error": str(e)}

    current_time = datetime.now(trading_engine.tz).time()

    trades = await trading_engine.get_open_trades()
    positions = []

    total_pnl_pct = 0
    total_pnl_dollars = 0

    for trade in trades:
        entry_option = float(trade["entry_option_price"])
        strike = Decimal(str(trade["strike"]))
        option_type = trade["option_type"]

        # Get Schwab client for this trade's account
        trade_client = trading_engine.schwab_clients.get(trade.get("schwab_account"))

        # Track when the price was updated
        price_updated_at = None

        # Initialize quote to None
        quote = None

        # For simulated/demo trades, just use entry option price (shows at entry state)
        if trade.get("price_source") == "simulated":
            # Demo/historical trade: show at entry state with P&L = 0
            current_option = entry_option
            price_updated_at = None  # Don't show age for simulated trades
        else:
            # Live trade: get current option price from live data
            # Calculate current option price (uses live data if streaming)
            try:
                quote = await trading_engine._get_option_quote(
                    Decimal(str(current_price)),
                    strike,
                    option_type,
                    current_time,
                    trade.get("option_symbol"),
                    trade_client
                )
                current_option = float(quote.price)
                # Use current time as the price update timestamp
                price_updated_at = datetime.now(pytz.UTC)
            except (ValueError, Exception) as e:
                # If we can't get live price (e.g., Schwab auth error), use entry price
                log_warning(f"Failed to get live option price for trade {trade['id']}: {e}")
                current_option = entry_option
                price_updated_at = None

        _, pnl_pct, pnl_dollars = calculate_pnl(entry_option, current_option, use_decimal=False)

        total_pnl_pct += pnl_pct
        total_pnl_dollars += pnl_dollars

        # Calculate peak/drawdown in dollars
        peak_pnl_pct = float(trade.get("peak_pnl_pct", 0) or 0)
        max_drawdown_pct = float(trade.get("max_drawdown_pct", 0) or 0)

        # Current P&L might exceed stored peak (peak only updates on price snapshots)
        if pnl_pct > peak_pnl_pct:
            peak_pnl_pct = pnl_pct

        peak_pnl_dollars = (peak_pnl_pct / 100) * entry_option * 100
        max_drawdown_dollars = (max_drawdown_pct / 100) * entry_option * 100

        # Calculate current Greeks for live trades
        current_delta = None
        current_iv = None
        current_gamma = None

        if trade.get("price_source") != "simulated" and quote is not None:
            # Only calculate for live trades when quote is available
            current_delta = float(quote.delta) if hasattr(quote, 'delta') and quote.delta else None
            current_iv = float(quote.iv) if hasattr(quote, 'iv') and quote.iv else None
            current_gamma = float(quote.gamma) if hasattr(quote, 'gamma') and quote.gamma else None

        positions.append({
            "id": str(trade["id"]),
            "opened_at": trade["opened_at"].isoformat(),
            "price_updated_at": price_updated_at.isoformat() if price_updated_at else None,
            "ticker": trade.get("ticker", "SPX"),
            "schwab_account": trade.get("schwab_account", "Demo"),
            "direction": trade.get("direction", "bullish" if trade["option_type"] == "call" else "bearish"),
            "option_type": trade["option_type"],
            "strike": float(trade["strike"]),
            "entry_price": float(trade["entry_price"]),
            "entry_option_price": entry_option,
            "entry_delta": float(trade["entry_delta"]) if trade.get("entry_delta") else None,
            "entry_iv": float(trade["entry_iv"]) if trade.get("entry_iv") else None,
            "entry_gamma": float(trade["entry_gamma"]) if trade.get("entry_gamma") else None,
            "current_price": current_price,
            "current_option_price": round(current_option, 2),
            "current_delta": current_delta,
            "current_iv": current_iv,
            "current_gamma": current_gamma,
            "exit_iv": None,
            "exit_gamma": None,
            "pnl_pct": round(pnl_pct),
            "pnl_dollars": round(pnl_dollars, 2),
            "peak_pnl_pct": round(peak_pnl_pct),
            "peak_pnl_dollars": round(peak_pnl_dollars, 2),
            "max_drawdown_pct": round(max_drawdown_pct),
            "max_drawdown_dollars": round(max_drawdown_dollars, 2),
            "profit_target": float(trade["profit_target_pct"]) if trade["profit_target_pct"] is not None else None,
            "stop_loss": float(trade["stop_loss_pct"]) if trade["stop_loss_pct"] is not None else None,
            "breakeven_triggered": trade.get("breakeven_triggered", False),
            "management_mode": trade.get("management_mode"),
            "is_live": trade.get("is_live", False),
            "tags": trade.get("tags", ""),
            "manual": trade.get("manual", False),
            "raw_confidence": int(trade.get("raw_score")) if trade.get("raw_score") is not None else None,
            "qualified_confidence": int(trade.get("qualified_score")) if trade.get("qualified_score") is not None else None,
            "qualification_details": trade.get("qualification_details"),
            "price_source": trade.get("price_source", "live"),
            # SPX price management fields
            "target_mode": trade.get("target_mode", "option_pct"),
            "spx_profit_target": float(trade["spx_profit_target"]) if trade.get("spx_profit_target") else None,
            "spx_stop_loss": float(trade["spx_stop_loss"]) if trade.get("spx_stop_loss") else None,
            "breakeven_mode": trade.get("breakeven_mode", "option_pct"),
            "spx_breakeven_price": float(trade["spx_breakeven_price"]) if trade.get("spx_breakeven_price") else None
        })

    # Get opening price (cached, fetched only once per day) - kept for backward compatibility
    open_price = get_spx_open_price()

    # Get previous close prices from levels table for all tickers
    spx_close = await get_reference_close_price("SPX")
    mes_current = await get_ticker_price("MES1")
    mes_close = await get_reference_close_price("MES1")
    mnq_current = await get_ticker_price("MNQ1")
    mnq_close = await get_reference_close_price("MNQ1")

    return {
        "current_price": current_price,
        "open_price": open_price,
        "open_price_timestamp": spx_open_price_timestamp.isoformat() if spx_open_price_timestamp else None,
        "price_time": datetime.now(pytz.UTC).isoformat(),
        "open_positions": len(positions),
        "positions": positions,
        "total_pnl_pct": round(total_pnl_pct),
        "total_pnl_dollars": round(total_pnl_dollars, 2),
        "ticker_prices": {
            "SPX": {
                "current": current_price,
                "reference": spx_close,
                "reference_type": "close"
            },
            "MES1": {
                "current": mes_current,
                "reference": mes_close,
                "reference_type": "close"
            },
            "MNQ1": {
                "current": mnq_current,
                "reference": mnq_close,
                "reference_type": "close"
            }
        }
    }


@app.get("/positions/closed", tags=["Positions"])
async def get_closed_positions():
    """Get closed positions from today."""
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading not initialized"}

    # Get today's closed trades
    today_start = datetime.now(trading_engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    closed_trades = await db_pool.fetch("""
        SELECT
            t.id, t.opened_at, t.closed_at, t.ticker, t.schwab_account, t.direction, t.option_type,
            t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
            t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
            t.option_pnl_pct, t.option_pnl_dollars, t.exit_reason, t.management_mode,
            t.is_live, t.tags, t.manual, t.breakeven_triggered,
            t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
            t.profit_target_pct, t.stop_loss_pct,
            t.stop_loss_option_price, t.profit_target_option_price,
            t.target_mode, t.spx_profit_target, t.spx_stop_loss, t.breakeven_mode, t.spx_breakeven_price,
            c.raw_score, c.qualified_score, c.qualification_details
        FROM trades t
        LEFT JOIN confidences c ON t.confidence_id = c.id
        WHERE t.status = 'closed'
        AND t.closed_at >= $1
        ORDER BY t.closed_at DESC
    """, today_start)

    positions = []
    for trade in closed_trades:
        positions.append({
            "id": str(trade["id"]),
            "opened_at": trade["opened_at"].isoformat(),
            "closed_at": trade["closed_at"].isoformat() if trade["closed_at"] else None,
            "ticker": trade.get("ticker", "SPX"),
            "schwab_account": trade.get("schwab_account", "Demo"),
            "direction": trade.get("direction", "bullish" if trade["option_type"] == "call" else "bearish"),
            "option_type": trade["option_type"],
            "strike": float(trade["strike"]),
            "entry_price": float(trade["entry_price"]),
            "exit_price": float(trade["exit_price"]) if trade["exit_price"] else None,
            "entry_option_price": float(trade["entry_option_price"]),
            "entry_delta": float(trade["entry_delta"]) if trade.get("entry_delta") else None,
            "entry_iv": float(trade["entry_iv"]) if trade.get("entry_iv") else None,
            "entry_gamma": float(trade["entry_gamma"]) if trade.get("entry_gamma") else None,
            "exit_option_price": float(trade["exit_option_price"]) if trade["exit_option_price"] else None,
            "exit_iv": float(trade["exit_iv"]) if trade.get("exit_iv") else None,
            "exit_gamma": float(trade["exit_gamma"]) if trade.get("exit_gamma") else None,
            "pnl_pct": round(float(trade["option_pnl_pct"])) if trade["option_pnl_pct"] else 0,
            "pnl_dollars": round(float(trade["option_pnl_dollars"]), 2) if trade["option_pnl_dollars"] else 0,
            "peak_pnl_pct": round(float(trade["peak_pnl_pct"])) if trade["peak_pnl_pct"] else 0,
            "max_drawdown_pct": round(float(trade["max_drawdown_pct"])) if trade["max_drawdown_pct"] else 0,
            "profit_target": float(trade["profit_target_pct"]) if trade["profit_target_pct"] is not None else None,
            "stop_loss": float(trade["stop_loss_pct"]) if trade["stop_loss_pct"] is not None else None,
            "stop_loss_option_price": float(trade["stop_loss_option_price"]) if trade.get("stop_loss_option_price") else None,
            "profit_target_option_price": float(trade["profit_target_option_price"]) if trade.get("profit_target_option_price") else None,
            "exit_reason": trade.get("exit_reason", ""),
            "management_mode": trade.get("management_mode"),
            "breakeven_triggered": trade.get("breakeven_triggered", False),
            "is_live": trade.get("is_live", False),
            "tags": trade.get("tags", ""),
            "manual": trade.get("manual", False),
            "raw_confidence": int(trade.get("raw_score")) if trade.get("raw_score") is not None else None,
            "qualified_confidence": int(trade.get("qualified_score")) if trade.get("qualified_score") is not None else None,
            "qualification_details": trade.get("qualification_details"),
            "price_source": trade.get("price_source", "live"),
            # SPX price management fields
            "target_mode": trade.get("target_mode", "option_pct"),
            "spx_profit_target": float(trade["spx_profit_target"]) if trade.get("spx_profit_target") else None,
            "spx_stop_loss": float(trade["spx_stop_loss"]) if trade.get("spx_stop_loss") else None,
            "breakeven_mode": trade.get("breakeven_mode", "option_pct"),
            "spx_breakeven_price": float(trade["spx_breakeven_price"]) if trade.get("spx_breakeven_price") else None
        })

    return {"positions": positions, "count": len(positions)}


@app.get("/positions/history", tags=["Positions"])
async def get_position_history(date: str = None):
    """
    Get historical closed positions by date.

    Query params:
        date: Date to fetch trades from (YYYY-MM-DD format). If not provided, returns last 30 days.

    Returns:
        {"positions": [...], "count": N}
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading not initialized"}

    # Parse date or use last 30 days
    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=trading_engine.tz)
            date_start = target_date.replace(hour=0, minute=0, second=0, microsecond=0)
            date_end = target_date.replace(hour=23, minute=59, second=59, microsecond=999999)
        except ValueError:
            return {"error": "Invalid date format. Use YYYY-MM-DD"}
    else:
        # Last 30 days
        date_end = datetime.now(trading_engine.tz)
        date_start = date_end - timedelta(days=30)

    closed_trades = await db_pool.fetch("""
        SELECT
            t.id, t.opened_at, t.closed_at, t.ticker, t.schwab_account, t.direction, t.option_type,
            t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
            t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
            t.option_pnl_pct, t.option_pnl_dollars, t.exit_reason, t.management_mode,
            t.is_live, t.tags, t.manual, t.breakeven_triggered,
            t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
            c.raw_score, c.qualified_score, c.qualification_details
        FROM trades t
        LEFT JOIN confidences c ON t.confidence_id = c.id
        WHERE t.status = 'closed'
        AND t.closed_at >= $1
        AND t.closed_at <= $2
        ORDER BY t.closed_at DESC
    """, date_start, date_end)

    positions = []
    for trade in closed_trades:
        entry_option = float(trade["entry_option_price"])
        peak_pnl_pct = float(trade["peak_pnl_pct"]) if trade["peak_pnl_pct"] else 0
        max_drawdown_pct = float(trade["max_drawdown_pct"]) if trade["max_drawdown_pct"] else 0

        # Calculate dollar values from percentages
        peak_pnl_dollars = (peak_pnl_pct / 100) * entry_option * 100
        max_drawdown_dollars = (max_drawdown_pct / 100) * entry_option * 100

        positions.append({
            "id": str(trade["id"]),
            "opened_at": trade["opened_at"].isoformat(),
            "closed_at": trade["closed_at"].isoformat() if trade["closed_at"] else None,
            "ticker": trade.get("ticker", "SPX"),
            "schwab_account": trade.get("schwab_account", "Demo"),
            "direction": trade.get("direction", "bullish" if trade["option_type"] == "call" else "bearish"),
            "option_type": trade["option_type"],
            "strike": float(trade["strike"]),
            "entry_price": float(trade["entry_price"]),
            "exit_price": float(trade["exit_price"]) if trade["exit_price"] else None,
            "entry_option_price": entry_option,
            "entry_delta": float(trade["entry_delta"]) if trade.get("entry_delta") else None,
            "entry_iv": float(trade["entry_iv"]) if trade.get("entry_iv") else None,
            "entry_gamma": float(trade["entry_gamma"]) if trade.get("entry_gamma") else None,
            "exit_option_price": float(trade["exit_option_price"]) if trade["exit_option_price"] else None,
            "exit_iv": float(trade["exit_iv"]) if trade.get("exit_iv") else None,
            "exit_gamma": float(trade["exit_gamma"]) if trade.get("exit_gamma") else None,
            "pnl_pct": round(float(trade["option_pnl_pct"])) if trade["option_pnl_pct"] else 0,
            "pnl_dollars": round(float(trade["option_pnl_dollars"]), 2) if trade["option_pnl_dollars"] else 0,
            "peak_pnl_pct": round(peak_pnl_pct),
            "peak_pnl_dollars": round(peak_pnl_dollars, 2),
            "max_drawdown_pct": round(max_drawdown_pct),
            "max_drawdown_dollars": round(max_drawdown_dollars, 2),
            "exit_reason": trade.get("exit_reason", ""),
            "management_mode": trade.get("management_mode"),
            "breakeven_triggered": trade.get("breakeven_triggered", False),
            "is_live": trade.get("is_live", False),
            "tags": trade.get("tags", ""),
            "manual": trade.get("manual", False),
            "raw_confidence": int(trade.get("raw_score")) if trade.get("raw_score") is not None else None,
            "qualified_confidence": int(trade.get("qualified_score")) if trade.get("qualified_score") is not None else None,
            "qualification_details": trade.get("qualification_details"),
            "price_source": trade.get("price_source", "live"),
        })

    return {"positions": positions, "count": len(positions)}


@app.get("/positions/summary", tags=["Positions"])
async def get_positions_summary():
    """Get position summary stats for dashboard."""
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading not initialized"}

    # Get current SPX price from Schwab (live data, not stale price_snapshots)
    try:
        current_price = await get_current_spx_price()
    except ValueError as e:
        return {"error": str(e)}

    current_time = datetime.now(trading_engine.tz).time()

    # Get open trades
    trades = await trading_engine.get_open_trades()

    total_pnl_dollars = 0
    breakeven_count = 0

    # Calculate P&L for open positions
    for trade in trades:
        entry_option = float(trade["entry_option_price"])
        strike = Decimal(str(trade["strike"]))
        option_type = trade["option_type"]

        if trade.get("breakeven_triggered", False):
            breakeven_count += 1

        # For simulated/demo trades, use entry price (P&L = 0)
        if trade.get("price_source") == "simulated":
            current_option = entry_option
        else:
            # Get the Schwab client for this trade's account
            account_name = trade.get("schwab_account", "Demo")
            trade_client = schwab_clients.get(account_name)

            try:
                quote = await trading_engine._get_option_quote(
                    Decimal(str(current_price)),
                    strike,
                    option_type,
                    current_time,
                    option_symbol=trade.get("option_symbol"),
                    schwab_client=trade_client
                )
                current_option = float(quote.price)
            except (ValueError, Exception) as e:
                # If we can't get live price (e.g., Schwab auth error), use entry price
                log_warning(f"Failed to get live option price for summary: {e}")
                current_option = entry_option

        pnl_dollars = (current_option - entry_option) * 100
        total_pnl_dollars += pnl_dollars

    # Add P&L from closed trades today
    today_start = datetime.now(trading_engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    closed_trades = await db_pool.fetch("""
        SELECT option_pnl_dollars
        FROM trades
        WHERE status = 'closed'
        AND closed_at >= $1
    """, today_start)

    closed_count = len(closed_trades)
    for trade in closed_trades:
        if trade["option_pnl_dollars"] is not None:
            total_pnl_dollars += float(trade["option_pnl_dollars"])

    return {
        "open_count": len(trades),
        "closed_count": closed_count,
        "breakeven_count": breakeven_count,
        "total_pnl_dollars": round(total_pnl_dollars, 2)
    }


# ==============================================================================
# REPLAY MODE ENDPOINTS
# ==============================================================================

# Global replay engine instance
simulation_engine = None


async def broadcast_replay_message(message: dict):
    """Broadcast replay message to all WebSocket clients."""
    if not active_websockets:
        return

    import json
    payload = json.dumps(message)
    await asyncio.gather(*[ws.send(payload) for ws in active_websockets], return_exceptions=True)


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
        from data_gap_detector import DataGapDetector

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
            simulation_engine = SimulationEngine(
                db_pool,
                trading_engine,
                broadcast_replay_message,
                tts_func=process_and_broadcast_alert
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
    """
    Get dates that have sufficient data for backtesting.
    Returns dates with both price snapshots and signal alerts.
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    tz = trading_engine.tz

    # Query dates with both price snapshots AND signals
    dates = await db_pool.fetch("""
        SELECT
            DATE(p.timestamp AT TIME ZONE $1) as date,
            COUNT(DISTINCT CASE WHEN a.alert_type = 'signal' THEN a.id END) as signal_count,
            COUNT(DISTINCT p.timestamp) as price_count
        FROM price_snapshots p
        LEFT JOIN alerts a
            ON DATE(p.timestamp AT TIME ZONE $1) = DATE(a.timestamp AT TIME ZONE $1)
            AND a.ticker = 'SPX'
        WHERE p.ticker = 'SPX'
            AND p.timestamp >= NOW() - INTERVAL '1 day' * $2
        GROUP BY DATE(p.timestamp AT TIME ZONE $1)
        HAVING COUNT(DISTINCT p.timestamp) >= 10  -- At least 10 price points
            AND COUNT(DISTINCT CASE WHEN a.alert_type = 'signal' THEN a.id END) >= 1  -- At least 1 signal
        ORDER BY date DESC
    """, str(tz), days)

    return {
        "available_dates": [
            {
                "date": row["date"].isoformat(),
                "signal_count": row["signal_count"],
                "price_snapshots": row["price_count"]
            }
            for row in dates
        ]
    }


async def backtest_date_range(dates_to_test: list, params: dict):
    """Run backtests for multiple dates and aggregate results."""
    all_trades = []
    all_skipped = []
    daily_results = []

    # Run backtest for each date
    for test_date in dates_to_test:
        # Temporarily override the date param
        single_date_params = {**params, "date": test_date.isoformat()}
        single_date_params.pop("date_range", None)  # Remove date_range

        # Run single day backtest
        result = await backtest_day(single_date_params)

        if "error" in result:
            continue  # Skip days with errors (e.g., no data)

        # Skip if missing required fields (e.g., backtest had no trades)
        if "total_pnl_dollars" not in result or "trades" not in result:
            continue

        # Collect trades and skipped signals
        all_trades.extend(result.get("trades_detail", []))
        all_skipped.extend(result.get("skipped_signals", []))

        # Track daily performance
        daily_results.append({
            "date": test_date.isoformat(),
            "trades": result["trades"],
            "pnl": result["total_pnl_dollars"],
            "win_rate": result["win_rate"]
        })

    if not all_trades:
        return {"error": "No trades found in date range"}

    # Aggregate metrics
    wins = [t for t in all_trades if t["pnl_pct"] > 0]
    losses = [t for t in all_trades if t["pnl_pct"] < 0]
    total_pnl = sum(t["pnl_dollars"] for t in all_trades)
    profit_factor = (sum(t["pnl_dollars"] for t in wins) / abs(sum(t["pnl_dollars"] for t in losses))) if losses else 0

    # Time of day analysis
    from collections import defaultdict
    time_analysis = defaultdict(lambda: {"count": 0, "wins": 0, "total_pnl": 0})

    for trade in all_trades:
        # Extract hour from entry time
        entry_time = datetime.fromisoformat(trade["entry_time"])
        hour = entry_time.strftime("%H:00")

        time_analysis[hour]["count"] += 1
        if trade["pnl_pct"] > 0:
            time_analysis[hour]["wins"] += 1
        time_analysis[hour]["total_pnl"] += trade["pnl_dollars"]

    # Calculate win rate and avg P&L per hour
    time_of_day_analysis = {}
    for hour, stats in time_analysis.items():
        time_of_day_analysis[hour] = {
            "count": stats["count"],
            "wins": stats["wins"],
            "win_rate": round(100 * stats["wins"] / stats["count"]) if stats["count"] > 0 else 0,
            "total_pnl": round(stats["total_pnl"]),
            "avg_pnl": round(stats["total_pnl"] / stats["count"]) if stats["count"] > 0 else 0
        }

    # Tag analysis (aggregate across all days)
    tag_stats = {}
    for trade in all_trades:
        for tag in trade.get("tags", []):
            if tag not in tag_stats:
                tag_stats[tag] = {"count": 0, "wins": 0, "total_pnl": 0}
            tag_stats[tag]["count"] += 1
            if trade["pnl_pct"] > 0:
                tag_stats[tag]["wins"] += 1
            tag_stats[tag]["total_pnl"] += trade["pnl_dollars"]

    return {
        "date_range": {
            "start": dates_to_test[0].isoformat(),
            "end": dates_to_test[-1].isoformat(),
            "days": len(dates_to_test)
        },
        "params": params,
        "signals_found": len(all_trades) + len(all_skipped),
        "signals_skipped": len(all_skipped),
        "trades": len(all_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100 * len(wins) / len(all_trades)) if all_trades else 0,
        "total_pnl_dollars": round(total_pnl),
        "avg_win_dollars": round(sum(t["pnl_dollars"] for t in wins) / len(wins)) if wins else 0,
        "avg_loss_dollars": round(sum(t["pnl_dollars"] for t in losses) / len(losses)) if losses else 0,
        "profit_factor": round(profit_factor, 2),
        "max_drawdown_pct": min((t.get("max_drawdown_pct", 0) for t in all_trades), default=0),
        "tag_analysis": tag_stats,
        "time_of_day_analysis": time_of_day_analysis,
        "daily_results": daily_results,
        "trades_detail": all_trades[:100],  # Limit to first 100 for performance
        "skipped_signals": all_skipped[:50]  # Limit skipped signals
    }


@app.post("/backtest", tags=["Backtesting"])
async def backtest_day(params: dict):
    """
    Backtest a single day or date range with alternate trading/signal_qualification parameters.

    Example (single day):
    curl -X POST http://localhost:8000/backtest \
      -H "Content-Type: application/json" \
      -d '{
        "date": "2025-12-16",
        "signal_qualification": {
          "proximity": {"near_support": 20, "into_resistance": -25}
        }
      }'

    Example (date range):
    curl -X POST http://localhost:8000/backtest \
      -H "Content-Type": "application/json" \
      -d '{
        "date_range": {"start": "2025-12-01", "end": "2025-12-15"},
        "signal_qualification": {"proximity": {"near_support": 25}}
      }'
    """
    await get_db_pool()

    if not trading_engine:
        return {"error": "Trading engine not initialized"}

    # Check if date range or single date
    date_range_param = params.get("date_range")
    if date_range_param:
        # Multi-date backtest
        start_str = date_range_param.get("start")
        end_str = date_range_param.get("end")

        try:
            start_date = date.fromisoformat(start_str)
            end_date = date.fromisoformat(end_str)
        except (ValueError, AttributeError):
            return {"error": f"Invalid date range format"}

        # Generate list of dates
        dates_to_test = []
        current = start_date
        while current <= end_date:
            dates_to_test.append(current)
            current += timedelta(days=1)

        # Run backtest for each date and aggregate
        return await backtest_date_range(dates_to_test, params)
    else:
        # Single date backtest (existing logic)
        date_str = params.get("date", date.today().isoformat())
        try:
            backtest_date = date.fromisoformat(date_str)
        except ValueError:
            return {"error": f"Invalid date format: {date_str}"}

    # Build signal qualifier config with overrides
    base_qualifier_config = config.get("signal_qualification", {})
    qualifier_override = params.get("signal_qualification", {})
    qualifier_config = deep_merge(base_qualifier_config, qualifier_override)

    # Select mode (from param or use default)
    trading_config = config.get("trading", {})
    mode_name = params.get("mode", trading_config.get("default_mode", "runner"))
    modes = trading_config.get("modes", {})
    mode_config = modes.get(mode_name, {})

    # Debug: Check what's in mode_config
    log_info(f"🔍 DEBUG: mode_name={mode_name}, mode_config keys={list(mode_config.keys())}, modes available={list(modes.keys())}")

    # Build trading config with mode defaults + overrides
    profit_target = params.get("profit_target_pct", mode_config.get("profit_target_pct", 50))
    stop_loss = params.get("stop_loss_pct", mode_config.get("stop_loss_pct", 30))
    max_open = params.get("max_open_trades", trading_config.get("max_open_trades", 10))

    # Inject mode-specific stop/target into qualifier config (if not explicitly overridden)
    # Note: null profit_target means "no fixed target" - use a very high value (500%) so it never hits
    if "profit_target_pct" not in qualifier_override:
        qualifier_config["profit_target_pct"] = profit_target if profit_target is not None else 500
    if "stop_loss_pct" not in qualifier_override:
        qualifier_config["stop_loss_pct"] = stop_loss if stop_loss is not None else 30

    # Debug logging
    log_info(f"🔍 Backtest mode={mode_name}, profit_target={qualifier_config.get('profit_target_pct')}%, stop_loss={qualifier_config.get('stop_loss_pct')}%")

    be_config_base = mode_config.get("breakeven", trading_config.get("breakeven", {}))
    be_config = params.get("breakeven", be_config_base)
    be_enabled = be_config.get("enabled", False)
    be_trigger = be_config.get("trigger_pct", 25)
    be_lock = be_config.get("lock_pct", 2)

    eod_risk = params.get("eod_risk_close", trading_config.get("eod_risk_close", {}))
    eod_risk_enabled = eod_risk.get("enabled", False)
    eod_risk_minutes = eod_risk.get("minutes_before_close", 1)
    eod_risk_min_itm = eod_risk.get("min_itm_points", 5)

    tz = trading_engine.tz

    # Create signal qualifier with merged config
    signal_qualifier = SignalQualifier(qualifier_config, tz)

    # Load signals (from custom CSV or database)
    custom_signals_csv = params.get("custom_signals")

    if custom_signals_csv:
        # Parse custom signals from CSV (supports TradingView Pine Logs format)
        import csv
        import io
        import re
        import pytz

        signals = []
        lines = custom_signals_csv.strip().split('\n')

        # Detect format by checking first data line
        first_data_line = None
        for line in lines:
            if line and not line.startswith('time,') and not line.startswith('ticker,'):
                first_data_line = line
                break

        is_tv_log_format = first_data_line and first_data_line.startswith('[')

        if is_tv_log_format:
            # TradingView Pine Logs format: [2025-12-19T07:00:00.000-08:00]: SPX,bullish,6830.52,78,message
            for line in lines:
                if not line or line.startswith('ticker,') or line.startswith('[2024'):  # Skip header and old entries
                    continue

                # Extract timestamp and CSV data
                match = re.match(r'\[([^\]]+)\]:\s*(.+)', line)
                if not match:
                    continue

                timestamp_str, csv_data = match.groups()

                # Parse timestamp (ISO 8601 format with timezone)
                signal_dt = datetime.fromisoformat(timestamp_str)
                signal_dt_utc = signal_dt.astimezone(pytz.UTC)

                # Parse CSV data (may have optional time column from older indicator version)
                parts = csv_data.split(',', 5)  # Split max 6 parts

                # Detect if first column is time (HH:MM format) or ticker
                if ':' in parts[0] and len(parts[0].strip()) <= 5:
                    # Format: time,ticker,direction,price,confidence,message
                    if len(parts) < 5:
                        continue
                    ticker = parts[1].strip()
                    direction = parts[2].strip()
                    price = float(parts[3].strip())
                    confidence = int(parts[4].strip())
                    message = parts[5].strip() if len(parts) > 5 else ''
                else:
                    # Format: ticker,direction,price,confidence,message
                    if len(parts) < 4:
                        continue
                    ticker = parts[0].strip()
                    direction = parts[1].strip()
                    price = float(parts[2].strip())
                    confidence = int(parts[3].strip())
                    message = parts[4].strip() if len(parts) > 4 else ''

                signals.append({
                    'id': None,
                    'ticker': ticker,
                    'source': 'custom',
                    'message': message,
                    'direction': direction,
                    'confidence': confidence,
                    'price': price,
                    'alert_type': 'signal',
                    'timestamp': signal_dt_utc
                })
        else:
            # Legacy format: time,ticker,direction,price,confidence,message
            reader = csv.DictReader(io.StringIO(custom_signals_csv.strip()))
            pacific = pytz.timezone(str(tz))

            for row in reader:
                time_str = row['time'].strip()
                hours, minutes = time_str.split(':')

                signal_dt = pacific.localize(
                    datetime(backtest_date.year, backtest_date.month, backtest_date.day,
                            int(hours), int(minutes), 0)
                )
                signal_dt_utc = signal_dt.astimezone(pytz.UTC)

                signals.append({
                    'id': None,
                    'ticker': row.get('ticker', 'SPX').strip(),
                    'source': 'custom',
                    'message': row.get('message', '').strip(),
                    'direction': row['direction'].strip(),
                    'confidence': int(row['confidence']),
                    'price': float(row['price']),
                    'alert_type': 'signal',
                    'timestamp': signal_dt_utc
                })
    else:
        # Load from database
        signals = await db_pool.fetch("""
                                      SELECT *
                                      FROM alerts
                                      WHERE ticker = 'SPX'
                                        AND DATE(timestamp AT TIME ZONE $1) = $2
                                        AND alert_type = 'signal'
                                        AND direction IS NOT NULL
                                      ORDER BY timestamp
                                      """, str(tz), backtest_date)

    # Load price snapshots
    prices = await db_pool.fetch("""
                                 SELECT price, timestamp
                                 FROM price_snapshots
                                 WHERE ticker = 'SPX'
                                   AND DATE(timestamp AT TIME ZONE $1) = $2
                                 ORDER BY timestamp
                                 """, str(tz), backtest_date)

    if not prices:
        return {"error": f"No price data for {date_str}"}

    # Load all levels for the day (keyed by timestamp for lookup)
    # SPX signals use MES1 levels (volume-based analysis)
    from signal_qualifier import map_ticker_for_levels
    level_ticker = map_ticker_for_levels('SPX')

    all_levels = await db_pool.fetch("""
                                     SELECT name, price, timestamp
                                     FROM levels
                                     WHERE ticker = $1
                                       AND DATE(timestamp AT TIME ZONE $2) = $3
                                     ORDER BY timestamp
                                     """, level_ticker, str(tz), backtest_date)

    # Load FVG zones
    fvg_zones = await db_pool.fetch("""
                                    SELECT
                                        CASE
                                            WHEN name = 'demand' THEN 'bullish'
                                            WHEN name = 'supply' THEN 'bearish'
                                            ELSE name
                                        END as direction,
                                        top_price as top,
                                        bottom_price as bottom,
                                        timestamp as created_at,
                                        invalidated_at
                                    FROM zones
                                    WHERE ticker = $1
                                      AND DATE(timestamp AT TIME ZONE $2) = $3
                                    ORDER BY timestamp
                                    """, level_ticker, str(tz), backtest_date)

    price_timeline = [(p["timestamp"], float(p["price"])) for p in prices]

    def get_levels_at(ts) -> dict:
        """Get most recent levels at timestamp."""
        levels = {}
        for row in all_levels:
            if row["timestamp"] <= ts:
                levels[row["name"]] = float(row["price"])
        return levels

    def get_active_fvgs_at(ts) -> list:
        """Get active FVG zones at timestamp."""
        active = []
        for fvg in fvg_zones:
            if fvg["created_at"] <= ts:
                # Zone is active if not invalidated, or invalidated after this timestamp
                if not fvg["invalidated_at"] or fvg["invalidated_at"] > ts:
                    active.append({
                        "direction": fvg["direction"],
                        "top": float(fvg["top"]),
                        "bottom": float(fvg["bottom"])
                    })
        return active

    def get_price_at(ts):
        price = None
        for pts, p in price_timeline:
            if pts <= ts:
                price = p
            else:
                break
        return price

    async def get_option_price(underlying, strike, option_type, current_time):
        quote = await trading_engine._get_option_quote(
            Decimal(str(underlying)),
            Decimal(str(strike)),
            option_type,
            current_time
        )
        return float(quote.price)

    # Simulation state
    open_trades = []
    closed_trades = []
    trade_log = []
    skipped_signals = []

    # Process signals
    for signal in signals:
        signal_time = signal["timestamp"].astimezone(tz)
        current_time = signal_time.time()
        direction = signal["direction"]
        price = float(signal["price"]) if signal["price"] else get_price_at(signal_time)

        if not price:
            continue

        if current_time < trading_engine.market_open or current_time >= trading_engine.market_close:
            continue

        # Check if we should skip qualification (use raw confidence)
        skip_qualification = params.get("skip_qualification", False)

        if skip_qualification:
            # Use raw TradingView confidence without qualification
            from signal_qualifier import QualificationResult
            raw_confidence = signal["confidence"] or 50
            qualification_result = QualificationResult(
                action="accept",
                confidence=raw_confidence,
                original_confidence=raw_confidence,
                tags=["raw_signal"],
                skip_reason=None
            )
        else:
            # Get levels and FVGs at signal time
            levels = get_levels_at(signal_time)
            active_fvgs = get_active_fvgs_at(signal_time)

            # Run signal qualification
            qualification_result = signal_qualifier.process(
                signal={"direction": direction, "confidence": signal["confidence"] or 50, "price": price},
                levels=levels,
                current_price=price,
                fvg_zones=active_fvgs
            )

        if qualification_result.action == "skip":
            skipped_signals.append({
                "time": signal_time.isoformat(),
                "direction": direction,
                "original_confidence": qualification_result.original_confidence,
                "qualified_confidence": qualification_result.confidence,
                "reason": qualification_result.skip_reason,
                "tags": qualification_result.tags
            })
            trade_log.append(
                f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - {qualification_result.skip_reason} (conf: {qualification_result.original_confidence} -> {qualification_result.confidence})")
            continue

        # Apply tag whitelist filter
        tag_whitelist = params.get("tag_whitelist", [])
        if tag_whitelist:
            # Check if ANY of the trade's tags are in the whitelist
            has_whitelisted_tag = any(tag in tag_whitelist for tag in qualification_result.tags)
            if not has_whitelisted_tag:
                skipped_signals.append({
                    "time": signal_time.isoformat(),
                    "direction": direction,
                    "original_confidence": qualification_result.original_confidence,
                    "qualified_confidence": qualification_result.confidence,
                    "reason": f"tag whitelist filter (no whitelisted tags)",
                    "tags": qualification_result.tags
                })
                trade_log.append(
                    f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - tag whitelist filter (tags: {qualification_result.tags})")
                continue

        # Apply tag blacklist filter (Feature 2)
        tag_blacklist = params.get("tag_blacklist", [])
        if tag_blacklist:
            # Check if ANY of the trade's tags are in the blacklist
            has_blacklisted_tag = any(tag in tag_blacklist for tag in qualification_result.tags)
            if has_blacklisted_tag:
                blacklisted_tags = [tag for tag in qualification_result.tags if tag in tag_blacklist]
                skipped_signals.append({
                    "time": signal_time.isoformat(),
                    "direction": direction,
                    "original_confidence": qualification_result.original_confidence,
                    "qualified_confidence": qualification_result.confidence,
                    "reason": f"tag blacklist filter ({', '.join(blacklisted_tags)})",
                    "tags": qualification_result.tags
                })
                trade_log.append(
                    f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - tag blacklist filter ({', '.join(blacklisted_tags)})")
                continue

        # Check minimum confidence threshold
        min_confidence = qualifier_config.get("min_confidence", 0)
        if qualification_result.confidence < min_confidence:
            skipped_signals.append({
                "time": signal_time.isoformat(),
                "direction": direction,
                "original_confidence": qualification_result.original_confidence,
                "qualified_confidence": qualification_result.confidence,
                "reason": f"qualified_confidence ({qualification_result.confidence}) below minimum ({min_confidence})",
                "tags": qualification_result.tags
            })
            trade_log.append(
                f"{signal_time.strftime('%H:%M')} SKIP {direction.upper()} - below min_confidence {min_confidence} (conf: {qualification_result.original_confidence} -> {qualification_result.confidence})")
            continue

        if len(open_trades) >= max_open:
            continue

        option_type = "call" if direction == "bullish" else "put"

        # Close opposite direction trades
        opposite_type = "put" if option_type == "call" else "call"
        for trade in open_trades[:]:
            if trade["option_type"] == opposite_type:
                exit_option = await get_option_price(price, trade["strike"], trade["option_type"], current_time)
                _, pnl_pct, pnl_dollars = calculate_pnl(trade["entry_option"], exit_option, use_decimal=False)

                closed_trades.append({
                    **trade,
                    "exit_time": signal_time.isoformat(),
                    "exit_price": price,
                    "exit_option": round(exit_option, 2),
                    "exit_reason": "direction_change",
                    "pnl_pct": round(pnl_pct),
                    "pnl_dollars": round(pnl_dollars)
                })
                open_trades.remove(trade)
                trade_log.append(
                    f"{signal_time.strftime('%H:%M')} CLOSE {opposite_type.upper()} {trade['strike']} - direction_change ({pnl_pct:+.0f}%)")

        # Open new trade with qualified parameters
        strike = trading_engine.simulator.round_to_strike(Decimal(str(price)))
        entry_option = await get_option_price(price, strike, option_type, current_time)

        trade = {
            "entry_time": signal_time.isoformat(),
            "direction": direction,
            "option_type": option_type,
            "entry_price": price,
            "strike": float(strike),
            "entry_option": round(entry_option, 2),
            "original_confidence": qualification_result.original_confidence,
            "qualified_confidence": qualification_result.confidence,
            "stop_loss_pct": qualification_result.stop_loss_pct,
            "profit_target_pct": qualification_result.profit_target_pct,
            "breakeven_triggered": False,
            "max_drawdown_pct": 0,
            "tags": qualification_result.tags
        }
        open_trades.append(trade)
        trade_log.append(
            f"{signal_time.strftime('%H:%M')} OPEN {option_type.upper()} {strike} @ ${entry_option:.2f} (conf: {qualification_result.original_confidence} -> {qualification_result.confidence}, tags: {qualification_result.tags})")

    # Process price updates (same as before, but use trade-specific stop/target)
    for ts, price in price_timeline:
        ts_tz = ts.astimezone(tz)
        current_time = ts_tz.time()

        if current_time < trading_engine.market_open:
            continue

        # EOD risk close
        if eod_risk_enabled:
            risk_time = (datetime.combine(backtest_date, trading_engine.market_close) -
                         timedelta(minutes=eod_risk_minutes)).time()

            if current_time >= risk_time and current_time < trading_engine.market_close:
                for trade in open_trades[:]:
                    strike = trade["strike"]
                    option_type = trade["option_type"]

                    if option_type == "call":
                        itm_amount = price - strike
                    else:
                        itm_amount = strike - price

                    if itm_amount < eod_risk_min_itm:
                        exit_option = await get_option_price(price, strike, option_type, current_time)
                        _, pnl_pct, pnl_dollars = calculate_pnl(trade["entry_option"], exit_option, use_decimal=False)

                        closed_trades.append({
                            **trade,
                            "exit_time": ts_tz.isoformat(),
                            "exit_price": price,
                            "exit_option": round(exit_option, 2),
                            "exit_reason": "eod_risk",
                            "pnl_pct": round(pnl_pct),
                            "pnl_dollars": round(pnl_dollars)
                        })
                        open_trades.remove(trade)
                        trade_log.append(
                            f"{ts_tz.strftime('%H:%M')} CLOSE {trade['option_type'].upper()} {trade['strike']} - EOD risk ({pnl_pct:+.0f}%)")

        # Settlement
        if current_time >= trading_engine.market_close:
            for trade in open_trades[:]:
                exit_option = await get_option_price(price, trade["strike"], trade["option_type"],
                                               trading_engine.market_close)
                _, pnl_pct, pnl_dollars = calculate_pnl(trade["entry_option"], exit_option, use_decimal=False)

                closed_trades.append({
                    **trade,
                    "exit_time": ts_tz.isoformat(),
                    "exit_price": price,
                    "exit_option": round(exit_option, 2),
                    "exit_reason": "settlement",
                    "pnl_pct": round(pnl_pct),
                    "pnl_dollars": round(pnl_dollars)
                })
                trade_log.append(
                    f"{ts_tz.strftime('%H:%M')} SETTLE {trade['option_type'].upper()} {trade['strike']} ({pnl_pct:+.0f}%)")
            open_trades.clear()
            break

        # Check stops/targets with trade-specific parameters
        for trade in open_trades[:]:
            current_option = await get_option_price(price, trade["strike"], trade["option_type"], current_time)
            _, pnl_pct, _ = calculate_pnl(trade["entry_option"], current_option, use_decimal=False)

            if pnl_pct < trade["max_drawdown_pct"]:
                trade["max_drawdown_pct"] = pnl_pct

            # Use trade-specific stop/target
            trade_stop = trade.get("stop_loss_pct", stop_loss)
            trade_target = trade.get("profit_target_pct", profit_target)

            # Build mode config for exit checker (backtest only supports breakeven)
            simple_mode_config = {
                "breakeven": be_config if be_enabled else {"enabled": False}
            }

            # Check exit conditions using shared logic
            exit_result = check_exit_conditions(
                pnl_pct=pnl_pct,
                peak_pnl_pct=trade.get("max_drawdown_pct", 0),  # Not tracking peak in backtest
                profit_target=trade_target,
                stop_loss=trade_stop,
                mode_config=simple_mode_config,
                breakeven_triggered=trade["breakeven_triggered"],
                minutes_to_close=9999,  # No time decay in backtest
                num_open_trades=len(open_trades),
                scale_out_pct=100.0
            )

            # Update breakeven status if just triggered
            if exit_result.breakeven_just_triggered:
                trade["breakeven_triggered"] = True
                trade_log.append(
                    f"{ts_tz.strftime('%H:%M')} 🔒 BE triggered for {trade['option_type'].upper()} {trade['strike']} at {pnl_pct:.0f}%")

            if exit_result.should_exit:
                _, _, pnl_dollars = calculate_pnl(trade["entry_option"], current_option, use_decimal=False)

                closed_trades.append({
                    **trade,
                    "exit_time": ts_tz.isoformat(),
                    "exit_price": price,
                    "exit_option": round(current_option, 2),
                    "exit_reason": exit_result.exit_reason,
                    "pnl_pct": round(pnl_pct),
                    "pnl_dollars": round(pnl_dollars)
                })
                open_trades.remove(trade)
                trade_log.append(
                    f"{ts_tz.strftime('%H:%M')} CLOSE {trade['option_type'].upper()} {trade['strike']} - {exit_result.exit_reason} ({pnl_pct:+.0f}%)")

    # Calculate stats
    if not closed_trades:
        return {
            "date": date_str,
            "params": params,
            "signals_found": len(signals),
            "signals_skipped": len(skipped_signals),
            "trades": 0,
            "message": "No trades generated",
            "skipped_signals": skipped_signals[:20],
            "trade_log": trade_log
        }

    wins = [t for t in closed_trades if t["pnl_pct"] > 0]
    losses = [t for t in closed_trades if t["pnl_pct"] <= 0]
    total_pnl = sum(t["pnl_dollars"] for t in closed_trades)

    gross_wins = sum(t["pnl_pct"] for t in wins) if wins else 0
    gross_losses = abs(sum(t["pnl_pct"] for t in losses)) if losses else 0

    if gross_losses > 0:
        profit_factor = round(gross_wins / gross_losses, 2)
    else:
        profit_factor = 999.99

    max_drawdown = min(t.get("max_drawdown_pct", 0) for t in closed_trades)

    # Tag analysis
    tag_stats = {}
    for trade in closed_trades:
        for tag in trade.get("tags", []):
            if tag not in tag_stats:
                tag_stats[tag] = {"count": 0, "wins": 0, "total_pnl": 0}
            tag_stats[tag]["count"] += 1
            if trade["pnl_pct"] > 0:
                tag_stats[tag]["wins"] += 1
            tag_stats[tag]["total_pnl"] += trade["pnl_dollars"]

    return {
        "date": date_str,
        "params": {
            "mode": mode_name,
            "signal_qualification": qualifier_config,
            "profit_target_pct": profit_target,
            "stop_loss_pct": stop_loss,
            "max_open_trades": max_open,
            "breakeven": be_config if be_enabled else None,
            "eod_risk_close": eod_risk if eod_risk_enabled else None
        },
        "signals_found": len(signals),
        "signals_skipped": len(skipped_signals),
        "trades": len(closed_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100 * len(wins) / len(closed_trades)),
        "total_pnl_dollars": round(total_pnl),
        "avg_win_dollars": round(sum(t["pnl_dollars"] for t in wins) / len(wins)) if wins else 0,
        "avg_loss_dollars": round(sum(t["pnl_dollars"] for t in losses) / len(losses)) if losses else 0,
        "profit_factor": profit_factor,
        "max_drawdown_pct": round(max_drawdown),
        "tag_analysis": tag_stats,
        "trade_log": trade_log,
        "trades_detail": closed_trades,
        "skipped_signals": skipped_signals[:20]
    }


def deep_merge(base: dict, override: dict) -> dict:
    """Deep merge two dicts, override takes precedence."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result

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
                                           FROM price_snapshots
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
            "price_snapshots": prices_deleted,
            "levels": levels_deleted,
            "daily_reports": reports_deleted
        }
    }


@app.get("/options/status", tags=["System"])
async def options_status():
    await get_db_pool()  # Ensure initialized

    underlying_price = 0
    if schwab_client:
        try:
            underlying_price = schwab_client.get_underlying_price()
        except:
            pass

    return {
        "client": "schwab_rest" if schwab_client else "none",
        "live_trading": config.get("trading", {}).get("live_trading", False),
        "underlying_price": underlying_price,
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
                    await broadcast_positions_snapshot()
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
                    asyncio.create_task(process_and_broadcast_alert(msg, voice, "⚡"))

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
                    asyncio.create_task(process_and_broadcast_alert(msg, voice, icons))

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
                    asyncio.create_task(process_and_broadcast_alert(message, voice, "📢"))

                    played_today.add(i)

            except Exception as e:
                log_error(f"Error processing announcement {i}: {e}")
                traceback.print_exc()

        await asyncio.sleep(30)


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)