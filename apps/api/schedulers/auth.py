"""
Schwab Authentication Monitor

Monitors Schwab authentication status and alerts if failed/expired.
"""

import asyncio
from datetime import datetime

from utils.logger import log_warning, log_error
from utils.speech import select_voice, process_and_broadcast_alert


async def schwab_auth_monitor(
    get_trading_engine,
    get_kokoro_tts
):
    """
    Monitor Schwab authentication and alert if failed.

    Args:
        get_trading_engine: Function that returns trading engine
        get_kokoro_tts: Function that returns Kokoro TTS instance
    """
    last_schwab_error_time = None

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
