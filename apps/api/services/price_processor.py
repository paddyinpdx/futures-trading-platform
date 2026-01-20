"""
Price Processor Service

Single entry point for processing price updates from any source (TradingView, Schwab API).
Handles storage, caching, broadcasting, and triggering trade monitoring.
"""

import asyncio
from datetime import datetime
from typing import Optional

import pytz

from events import PriceUpdatedEvent, get_event_bus
from repositories.prices import PriceRepository
from utils.instruments import is_market_hours_for_ticker
from utils.logger import log_debug, log_error, log_info
from utils.speech import process_and_broadcast_alert, select_icons, select_voice


async def process_price_update(
    ticker: str,
    price: float,
    source: str,
    db_pool,
    underlying_prices_cache: dict,
    trading_engine=None,
    kokoro_tts=None,
    timeframe: Optional[str] = None,
) -> dict:
    """
    Process a price update from any source.

    This is the single entry point for all price updates. It handles:
    1. Store to database (underlying_prices table)
    2. Update in-memory cache
    3. Broadcast to WebSocket clients
    4. Trigger trade monitoring (if market hours for this ticker)

    Args:
        ticker: Normalized ticker symbol (e.g., MES1, MNQ1, SPX)
        price: Current price
        source: Price source identifier (e.g., "SCHWAB", "THETADATA")
        db_pool: Database connection pool
        underlying_prices_cache: In-memory price cache dict
        trading_engine: Trading engine instance for trade monitoring (optional)
        kokoro_tts: TTS instance for announcements (optional)
        timeframe: Optional timeframe (e.g., "1m", "5m")

    Returns:
        Dict with processing results
    """
    result = {
        "ticker": ticker,
        "price": price,
        "source": source,
        "cached": False,
        "stored": False,
        "broadcast": False,
        "trades_checked": False,
        "pending_triggered": 0,
        "trades_closed": 0,
    }

    # 1. Update in-memory cache (if ticker is tracked)
    if ticker in underlying_prices_cache:
        underlying_prices_cache[ticker]["price"] = price
        underlying_prices_cache[ticker]["last_update"] = datetime.now(pytz.UTC)
        result["cached"] = True

    # 2. Store to database
    if db_pool:
        try:
            price_repo = PriceRepository(db_pool)
            stored = await price_repo.insert_underlying_price(
                ticker=ticker,
                price=price,
                source=source,
                timeframe=timeframe,
            )
            result["stored"] = stored
        except Exception as e:
            log_error(f"Failed to store price to DB: {e}")

    # 3. Publish price event (subscriber handles WebSocket broadcast)
    try:
        price_event = PriceUpdatedEvent(
            ticker=ticker,
            price=price,
            timestamp=datetime.now(pytz.UTC),
            source=source,
        )
        await get_event_bus().publish("PriceUpdatedEvent", price_event)
        result["broadcast"] = True
    except Exception as e:
        log_error(f"Failed to publish price event: {e}")

    # 4. Trigger trade monitoring (if market hours for this ticker)
    if trading_engine and is_market_hours_for_ticker(ticker):
        result["trades_checked"] = True
        closed_trades = []

        try:
            # Check pending limit orders
            triggered = await trading_engine.check_pending_trades(ticker, price)
            if triggered:
                result["pending_triggered"] = len(triggered)
                for trade in triggered:
                    direction = trade.get("direction", "bullish")
                    direction_label = "LONG" if direction == "bullish" else "SHORT"
                    log_info(
                        f"Limit order triggered: {direction_label} {trade['ticker']} at {trade['entry_price']}",
                        "⚡",
                    )
                    if kokoro_tts:
                        msg = await trading_engine.format_trade_open_for_tts(trade)
                        voice = select_voice(msg)
                        asyncio.create_task(
                            process_and_broadcast_alert(kokoro_tts, msg, voice, "⚡")
                        )

            # Check simulation trades (price-based exit conditions)
            closed = await trading_engine.check_open_trades(ticker, price)
            closed_trades.extend(closed or [])

            # Check live trades (broker order status)
            live_closed = await trading_engine.check_live_trades(ticker)
            closed_trades.extend(live_closed)

            # Announce closed trades via TTS
            if closed_trades:
                result["trades_closed"] = len(closed_trades)
                log_info(
                    f"Trade monitor: Price ${price:.2f} triggered {len(closed_trades)} exit(s)"
                )
                for trade in closed_trades:
                    # Note: format_trade_close_for_tts is sync (unlike format_trade_open_for_tts)
                    # because it only uses data already in trade dict, no DB query needed
                    msg = trading_engine.format_trade_close_for_tts(trade)
                    log_info(f"TTS: {msg}", "🔊")
                    if kokoro_tts:
                        icons = select_icons(msg)
                        voice = select_voice(msg)
                        asyncio.create_task(
                            process_and_broadcast_alert(kokoro_tts, msg, voice, icons)
                        )

        except Exception as e:
            log_error(f"Error in trade monitoring: {e}")

    # Log the update
    tf_str = f" {timeframe}" if timeframe else ""
    log_debug(f"Price update: {ticker}{tf_str} ${price:.2f} {source}")

    return result
