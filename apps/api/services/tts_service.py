"""
Speech and Voice Utilities for Keryx TTS

Handles text normalization for speech, voice selection, icon selection,
and TTS audio generation/broadcasting via AWS Polly.
"""

import asyncio
import io
import json
import os
import re
import struct
import time
import traceback
from typing import Optional

import numpy as np
import soundfile as sf

from services.backtesting import is_backtest_running
from services.broadcaster import get_websockets
from utils.logger import log_debug, log_error, log_info


def _should_suppress_tts() -> bool:
    """
    Check if TTS should be suppressed.

    Returns True if:
    - A backtest is currently running
    - Running in test environment (KERYX_ENVIRONMENT=test)
    - TTS is explicitly disabled (DISABLE_TTS=true)
    """
    if is_backtest_running():
        return True
    if os.environ.get("KERYX_ENVIRONMENT") == "test":
        return True
    if os.environ.get("DISABLE_TTS", "").lower() in ("true", "1", "yes"):
        return True
    return False


# Audio configuration
SAMPLE_RATE = 16000  # PCM format supports 8000 or 16000 only

# Voice configuration (AWS Polly Generative voices)
DEFAULT_VOICE = "Ruth"
VOICE_BULLISH = "Ruth"
VOICE_BEARISH = "Matthew"

# How to speak acronyms
# - Value is None: pass through unchanged (Polly says it as one word)
# - Value is str: expand to phrase ("VAH" → "Value Area High")
# - Not in dict: spell out ("EMA" → "E M A")
ACRONYM_SPEECH = {
    # Phonetic respelling: "vee wap" (V as a letter, "wap" rhyming with "snap"),
    # not the one-word "vwap" Polly produces from the literal acronym.
    "VWAP": "vee wap",
    # Spell out letter by letter
    "POC": "P O C",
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
    "HTFPVTSWP": "High Time Frame Pivot Sweep",
    "LRCTAG": "Linear Regression Channel Tag",
}

# Icons configuration
ICON_INFO = "ℹ️"
ICON_BULLISH = "🟢"
ICON_BEARISH = "🔴"
ICON_TRADE_ALERT = "💥"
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


def normalize_for_speech(text: str) -> str:
    """Convert text to more speakable format."""
    result = text

    # 1. DECIMAL NUMBERS: "2.5" → "2 point 5"
    result = re.sub(r"(\d+)\.(\d+)", r"\1 point \2", result)

    # 2. PERCENTAGES: "50%" → "50 percent"
    result = re.sub(r"(\d+)%", r"\1 percent", result)

    # 3. DOLLAR AMOUNTS: "$500" → "500 dollars"
    result = re.sub(r"\$(\d+(?:,\d{3})*(?:\.\d{2})?)", r"\1 dollars", result)

    # 4. TIMEFRAMES: "5m" → "5 minutes", "1h" → "1 hour"
    timeframe_map = {
        "s": ("second", "seconds"),
        "m": ("minute", "minutes"),
        "h": ("hour", "hours"),
        "d": ("day", "days"),
        "w": ("week", "weeks"),
    }

    def expand_timeframe(match: re.Match[str]) -> str:
        num = match.group(1)
        unit = match.group(2).lower()
        if unit in timeframe_map:
            singular, plural = timeframe_map[unit]
            return f"{num} {singular if num == '1' else plural}"
        return match.group(0)

    result = re.sub(r"\b(\d+)([smhdw])\b", expand_timeframe, result, flags=re.IGNORECASE)

    # 5. TICKER SYMBOLS: "MES!" → "M E S 1!", "NQ1" → "N Q 1"
    def space_ticker(match: re.Match[str]) -> str:
        letters = match.group(1)
        numbers = match.group(2)
        punct = match.group(3) or ""
        spaced_letters = " ".join(letters)
        return f"{spaced_letters} {numbers}{punct}"

    result = re.sub(r"\b([A-Z]{2,})(\d+)([!?]?)\b", space_ticker, result)

    # 6. ACRONYMS: Expand, preserve, or spell out
    def transform_acronym(match: re.Match[str]) -> str:
        acronym = match.group(0)
        if acronym in ACRONYM_SPEECH:
            expansion = ACRONYM_SPEECH[acronym]
            return acronym if expansion is None else expansion
        return " ".join(acronym)  # Spell out unknown acronyms

    result = re.sub(r"\b[A-Z]{2,}\b", transform_acronym, result)

    # 7. LARGE NUMBERS: "1234" → "12 34", "12345" → "12 3 45"
    def phoneticize_number(match: re.Match[str]) -> str:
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
                parts.append(num[idx : idx + 2])
                idx += 2

        return " ".join(parts)

    result = re.sub(r"\b\d{4,}\b", phoneticize_number, result)

    # 8. LETTER-NUMBER COMBOS: "R1" → "R 1", "S2" → "S 2"
    result = re.sub(r"\b([A-Z])(\d+)\b", r"\1 \2", result)

    # 9. PRONUNCIATION FIXES
    # "close" (verb/noun): Polly defaults to adjective pronunciation (/kloʊs/ "nearby")
    # Replace with "cloze" which forces the correct /kloʊz/ ("market close", "close a trade")
    result = re.sub(r"\bclose\b", "cloze", result, flags=re.IGNORECASE)

    # 10. UNDERSCORES: "daily_loss_circuit_breaker" → "daily loss circuit breaker"
    result = result.replace("_", " ")

    # 11. COMMON SYMBOLS
    result = result.replace("&", " and ")
    result = result.replace("+", " plus ")
    result = result.replace("->", " to ")
    result = result.replace("=>", " implies ")

    # 12. CLEAN UP: Collapse multiple spaces
    result = re.sub(r"\s+", " ", result).strip()

    return result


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

    # Trade alert
    if "trade alert" in msg_lower:
        icons.append(ICON_TRADE_ALERT)

    if "emerging" in msg_lower:
        icons.append(ICON_EMERGING)

    # Level alert types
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

    # Levels: POC, RTH, Settlement
    level_keywords = ["poc", " rth", "settlement"]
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


def select_voice(message: str, requested_voice: Optional[str] = None) -> str:
    """Select voice based on message content or explicit request."""
    if requested_voice:
        return requested_voice

    msg_lower = message.lower()
    if "bullish" in msg_lower:
        return VOICE_BULLISH
    if "bearish" in msg_lower:
        return VOICE_BEARISH

    return DEFAULT_VOICE


async def _generate_polly_audio(text: str, voice: str) -> Optional[bytes]:
    """Generate audio via AWS Polly. Returns WAV bytes or None."""
    from main import app  # Lazy import to avoid circular

    polly_client = getattr(app.state, "polly_client", None)
    if not polly_client:
        return None

    loop = asyncio.get_event_loop()

    try:
        response = await loop.run_in_executor(
            None,
            lambda: polly_client.synthesize_speech(
                Text=text,
                OutputFormat="pcm",
                VoiceId=voice,
                Engine="generative",
                SampleRate=str(SAMPLE_RATE),
            ),
        )

        pcm_bytes = response["AudioStream"].read()
        pcm_array = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0

        wav_io = io.BytesIO()
        sf.write(wav_io, pcm_array, SAMPLE_RATE, format="WAV")
        wav_io.seek(0)
        return wav_io.getvalue()
    except Exception as e:  # noqa: BLE001 - Polly API can fail in various ways
        log_error(f"Polly TTS generation failed: {e}")
        return None


async def process_and_broadcast_alert(
    alert_text: str,
    voice: str = DEFAULT_VOICE,
    icons: str = ICON_INFO,
) -> None:
    """
    Generate TTS audio via AWS Polly and broadcast to all connected WebSocket clients.

    Args:
        alert_text: The text to synthesize and broadcast
        voice: Polly voice to use for synthesis
        icons: Icons to include in the broadcast header
    """
    # Suppress TTS during backtests, tests, or when explicitly disabled
    if _should_suppress_tts():
        log_debug(f"TTS suppressed: {alert_text}")
        return

    log_info(f"TTS: {alert_text}", "🔊")

    # Normalize for TTS pronunciation
    phrase_to_synthesize = normalize_for_speech(alert_text)

    try:
        audio_bytes = await _generate_polly_audio(phrase_to_synthesize, voice)
        if not audio_bytes:
            log_debug("TTS not available (Polly client not configured)")
            return

        log_debug(f"WAV buffer generated: {len(audio_bytes)} bytes")

    except Exception as e:  # noqa: BLE001 - TTS can fail in many ways (audio, model, etc.)
        log_error(f"CRITICAL ERROR in TTS Generation: {e}")
        traceback.print_exc()
        return

    # Create header and final payload
    text_header = json.dumps(
        {"text": alert_text, "format": "WAV", "voice": voice, "ts": int(time.time() * 1000)}
    ).encode("utf-8")
    header_payload = struct.pack(">I", len(text_header)) + text_header
    final_payload_to_send = header_payload + audio_bytes

    # Stream to all active clients
    active_ws = get_websockets()
    if not active_ws:
        log_info("No clients connected to receive audio.", "⚠️")
        return

    broadcast_tasks = [ws.send(final_payload_to_send) for ws in active_ws]
    await asyncio.gather(*broadcast_tasks, return_exceptions=True)


def announce(message: str, icons: str | None = None, voice: str | None = None) -> None:
    """Fire-and-forget TTS announcement. Auto-selects voice/icons if not provided."""
    resolved_voice = voice or select_voice(message)
    resolved_icons = icons or select_icons(message)
    asyncio.create_task(process_and_broadcast_alert(message, resolved_voice, resolved_icons))


async def notify_trade_error(
    source: str,
    error_msg: str,
    alert_id: str | None = None,
) -> None:
    """
    Broadcast a trade management error via WebSocket toast + TTS announcement.

    Reusable mechanism for surfacing trade errors to the user. Sends a
    TradeErrorEvent to the frontend (for toast notification) and announces
    via TTS so the error is immediately noticeable.

    Args:
        source: Alert source (e.g., "FVGREV", "BBREV_CROSS")
        error_msg: Human-readable error description
        alert_id: Optional alert UUID string for context
    """
    from datetime import datetime

    import pytz

    from domain.types import JsonValue
    from services.broadcaster import send_to_frontend, should_suppress_broadcast

    if not should_suppress_broadcast():
        payload: dict[str, JsonValue] = {
            "source": source,
            "error": error_msg,
            "alert_id": alert_id,
            "timestamp": datetime.now(pytz.UTC).isoformat(),
        }
        await send_to_frontend("TradeErrorEvent", payload)
    # TTS even during backtests would be noisy — only announce in live/sim mode.
    # Trade-error TTS is a system/safety announcement (not operator-silenceable via
    # the Notifications tab), so it fires unconditionally outside backtests.
    if not is_backtest_running():
        announce(f"Trade error for {source}: {error_msg}", icons="🚨")
