"""
Schwab Authentication Monitor

Monitors Schwab authentication status and alerts if failed/expired.
Only alerts during market hours.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time
from typing import TYPE_CHECKING, Callable

import pytz

from services.broadcaster import send_to_frontend
from utils.logger import log_error, log_info, log_warning
from services.tts_service import process_and_broadcast_alert, select_voice

if TYPE_CHECKING:
    from services.trading import TradeService
    from utils.tts import Kokoro


def is_market_hours() -> bool:
    """Check if we're during US market hours (6:30 AM - 1:00 PM PT on weekdays)."""
    pt = pytz.timezone("America/Los_Angeles")
    now = datetime.now(pt)

    # Skip weekends
    if now.weekday() >= 5:
        return False

    # Market hours: 6:30 AM - 1:00 PM PT (RTH)
    market_open = time(6, 30)
    market_close = time(13, 0)
    current_time = now.time()

    return market_open <= current_time <= market_close


async def broadcast_auth_status(authenticated: bool, message: str) -> None:
    """Broadcast auth status to web app for banner display."""
    await send_to_frontend(
        "SchwabAuthStatus",
        {
            "authenticated": authenticated,
            "message": message,
            "timestamp": datetime.now(pytz.UTC).isoformat(),
        },
    )


async def schwab_auth_monitor(
    get_trading_engine: Callable[[], TradeService | None],
    get_kokoro_tts: Callable[[], Kokoro | None],
) -> None:
    """
    Monitor Schwab authentication and alert if failed.

    Args:
        get_trading_engine: Function that returns trading engine
        get_kokoro_tts: Function that returns Kokoro TTS instance
    """
    last_schwab_error_time = None
    last_auth_status = None  # Track last status to avoid duplicate broadcasts

    while True:
        try:
            await asyncio.sleep(60)  # Check every 1 minute

            trading_engine = get_trading_engine()
            kokoro_tts = get_kokoro_tts()

            if not trading_engine or not trading_engine.schwab_clients:
                continue

            # Try to check if client is working
            try:
                # Test the token by checking if it's valid
                from brokers.schwab.auth import load_tokens

                tokens = load_tokens()

                if not tokens:
                    # Broadcast auth failure to web app (always, for banner)
                    if last_auth_status != "missing":
                        await broadcast_auth_status(
                            False, "Schwab token missing. Please re-authenticate."
                        )
                        last_auth_status = "missing"

                    # Only send voice alert during market hours
                    if is_market_hours():
                        current_time = datetime.now(pytz.UTC)
                        if (
                            last_schwab_error_time is None
                            or (current_time - last_schwab_error_time).total_seconds() > 55
                        ):
                            msg = "Warning: Schwab authentication token is missing. Please re-authenticate to continue trading."
                            voice = select_voice(msg)
                            asyncio.create_task(
                                process_and_broadcast_alert(kokoro_tts, msg, voice, "⚠️")
                            )
                            last_schwab_error_time = current_time
                            log_warning("Schwab auth missing - voice alert sent")
                else:
                    # Check if token is expired
                    expires_at = tokens.get("expires_at")
                    if expires_at:
                        exp_time = datetime.fromisoformat(expires_at)
                        # expires_at is stored in local time (naive), so compare with local time
                        if exp_time.tzinfo is None:
                            now = datetime.now()  # Local time (naive) for comparison
                        else:
                            now = datetime.now(pytz.UTC)
                        if now > exp_time:
                            # Broadcast auth failure to web app (always, for banner)
                            if last_auth_status != "expired":
                                await broadcast_auth_status(
                                    False, "Schwab token expired. Please re-authenticate."
                                )
                                last_auth_status = "expired"

                            # Only send voice alert during market hours
                            if is_market_hours():
                                current_time = datetime.now(pytz.UTC)
                                if (
                                    last_schwab_error_time is None
                                    or (current_time - last_schwab_error_time).total_seconds() > 55
                                ):
                                    msg = "Warning: Schwab authentication token has expired. Please re-authenticate to continue trading."
                                    voice = select_voice(msg)
                                    asyncio.create_task(
                                        process_and_broadcast_alert(kokoro_tts, msg, voice, "⚠️")
                                    )
                                    last_schwab_error_time = current_time
                                    log_warning("Schwab token expired - voice alert sent")
                        else:
                            # Token is valid - clear error state
                            if last_auth_status is not None and last_auth_status != "ok":
                                await broadcast_auth_status(True, "Schwab authenticated")
                                log_info("Schwab auth restored")
                            last_auth_status = "ok"
                            last_schwab_error_time = None

            except Exception as e:  # noqa: BLE001 - auth check failure
                # Broadcast auth failure to web app (always, for banner)
                if last_auth_status != "failed":
                    await broadcast_auth_status(False, f"Schwab auth check failed: {str(e)}")
                    last_auth_status = "failed"

                # Only send voice alert during market hours
                if is_market_hours():
                    current_time = datetime.now(pytz.UTC)
                    if (
                        last_schwab_error_time is None
                        or (current_time - last_schwab_error_time).total_seconds() > 55
                    ):
                        msg = "Warning: Schwab authentication has failed. Please re-authenticate to continue trading."
                        voice = select_voice(msg)
                        asyncio.create_task(
                            process_and_broadcast_alert(kokoro_tts, msg, voice, "⚠️")
                        )
                        last_schwab_error_time = current_time
                log_warning(f"Schwab auth check failed: {e}")

        except Exception as e:  # noqa: BLE001 - scheduler loop boundary
            log_error(f"Schwab monitor error: {e}")
