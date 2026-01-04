"""
Trade Monitor Scheduler

Checks open trades during market hours.
Replaces SPX1.pine PRICE alerts for trade management.
"""

import asyncio
from datetime import time as dt_time

from utils.logger import log_info, log_debug, log_warning
from utils.broadcaster import broadcast_price_update, broadcast_positions_snapshot
from utils.speech import select_voice, select_icons, process_and_broadcast_alert


async def trade_monitor_scheduler(
    config: dict, get_trading_engine, get_schwab_client, get_db_pool, get_kokoro_tts
):
    """
    Check open trades during market hours.
    Replaces SPX1.pine PRICE alerts for trade management.

    Args:
        config: Trading configuration dict
        get_trading_engine: Function that returns trading engine
        get_schwab_client: Function that returns Schwab client
        get_db_pool: Function that returns database pool
        get_kokoro_tts: Function that returns Kokoro TTS instance
    """
    # Get check interval from config (default 10 seconds for responsive stops)
    check_interval = config.get("simulation", {}).get("trade_check_interval", 10)

    while True:
        await asyncio.sleep(check_interval)

        trading_engine = get_trading_engine()
        schwab_client = get_schwab_client()
        db_pool = get_db_pool()
        kokoro_tts = get_kokoro_tts()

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

            current_time = trading_engine._current_time().time()

            # Check pending limit orders (trigger when price reached)
            triggered = await trading_engine.check_pending_trades("SPX", current_price)
            if triggered:
                for trade in triggered:
                    log_info(
                        f"Limit order triggered: {trade['option_type'].upper()} {trade['strike']}",
                        "⚡",
                    )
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
                log_info(
                    f"Trade monitor: Checked trades at ${current_price:.2f}, closed {len(closed)}"
                )

                # Announce closed trades
                for trade in closed:
                    msg = trading_engine.format_trade_close_for_tts(trade)
                    log_info(f"TTS: {msg}", "🔊")
                    icons = select_icons(msg)
                    voice = select_voice(msg)
                    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, icons))

        except Exception as e:
            log_warning(f"Trade monitor error: {e}")
