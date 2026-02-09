"""
Price Processor Service

Single entry point for processing price updates from any source (TradingView, Schwab API).
Handles storage, broadcasting, and triggering trade monitoring.
"""

import asyncio
from datetime import datetime
from typing import TYPE_CHECKING, Optional

import pytz

from domain.types import PriceUpdateResultDict, TradeRow, TradingEngineProtocol
from events import ErrorRaisedEvent, PriceUpdatedEvent, get_event_bus
from repositories.prices import PriceRepository
from utils.instruments import is_market_hours_for_ticker
from utils.logger import log_debug, log_error, log_info
from services.tts_service import process_and_broadcast_alert, select_icons, select_voice
from utils.tts_formatters import format_trade_close_for_tts, format_trade_open_for_tts

if TYPE_CHECKING:
    import asyncpg

    from services.error_service import ErrorService
    from tts.kokoro import Kokoro


async def process_price_update(
    ticker: str,
    price: float,
    source: str,
    db_pool: Optional["asyncpg.Pool[asyncpg.Record]"],
    trading_engine: Optional[TradingEngineProtocol] = None,
    kokoro_tts: Optional["Kokoro"] = None,
    error_service: Optional["ErrorService"] = None,
) -> PriceUpdateResultDict:
    """
    Process a price update from any source.

    This is the single entry point for all price updates. It handles:
    1. Store to database (prices table)
    2. Broadcast to WebSocket clients
    3. Trigger trade monitoring (if market hours for this ticker)

    Args:
        ticker: Normalized ticker symbol (e.g., MES1, MNQ1, SPX)
        price: Current price
        source: Price source identifier (e.g., "SCHWAB", "THETADATA")
        db_pool: Database connection pool
        trading_engine: Trading engine instance for trade monitoring (optional)
        kokoro_tts: TTS instance for announcements (optional)
        error_service: ErrorService instance for error reporting (optional)

    Returns:
        Dict with processing results
    """
    result: PriceUpdateResultDict = {
        "ticker": ticker,
        "price": price,
        "source": source,
        "stored": False,
        "broadcast": False,
        "trades_checked": False,
        "pending_triggered": 0,
        "trades_closed": 0,
    }

    # 1. Store to database (only for fresh prices from Schwab API)
    if source == "SCHWAB":
        if db_pool:
            try:
                price_repo = PriceRepository(db_pool)
                stored = await price_repo.insert_underlying_price(
                    ticker=ticker,
                    price=price,
                    source=source,
                )
                result["stored"] = stored
                if stored:
                    log_debug(f"Stored price to DB: {ticker} @ {price} (source={source})")
                else:
                    log_error(
                        f"Failed to store price to DB: {ticker} @ {price} - insert returned False"
                    )
            except Exception as e:  # noqa: BLE001 - DB storage failure
                log_error(f"Failed to store price to DB: {e}")
        else:
            # This is a critical error - db_pool should never be None
            if error_service:
                from services.error_service import ErrorSeverity

                await error_service.report_error(
                    exception=RuntimeError("db_pool is None - cannot store prices to database"),
                    context="price_storage",
                    severity=ErrorSeverity.CRITICAL,
                    notify_user=True,
                    error_code="DB_POOL_NULL",
                    details={"ticker": ticker, "price": price, "source": source},
                )
            else:
                log_error("CRITICAL: db_pool is None - cannot store prices to database!")
                # Fallback: Broadcast error event directly
                try:
                    error_event = ErrorRaisedEvent(
                        message="Database connection pool is not available. Prices are not being stored.",
                        timestamp=datetime.now(pytz.UTC),
                        context="price_processor",
                        severity="critical",
                        error_code="DB_POOL_NULL",
                    )
                    await get_event_bus().publish("ErrorRaisedEvent", error_event)
                except Exception:  # noqa: BLE001 - event publish fallback
                    pass

    # 2. Publish price event (subscriber handles WebSocket broadcast)
    try:
        price_event = PriceUpdatedEvent(
            ticker=ticker,
            price=price,
            timestamp=datetime.now(pytz.UTC),
            source=source,
        )
        await get_event_bus().publish("PriceUpdatedEvent", price_event)
        result["broadcast"] = True
    except Exception as e:  # noqa: BLE001 - event publish failure
        log_error(f"Failed to publish price event: {e}")

    # 3. Trigger trade monitoring (if market hours for this ticker)
    # Note: allow_extended_hours not checked here (legacy path).
    # The primary live path uses TradeMonitoringSubscriber which reads the profile setting.
    if trading_engine and is_market_hours_for_ticker(ticker):
        result["trades_checked"] = True
        closed_trades: list[TradeRow] = []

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
                        msg = format_trade_open_for_tts(trade)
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
                    msg = format_trade_close_for_tts(trade)
                    log_info(f"TTS: {msg}", "🔊")
                    if kokoro_tts:
                        icons = select_icons(msg)
                        voice = select_voice(msg)
                        asyncio.create_task(
                            process_and_broadcast_alert(kokoro_tts, msg, voice, icons)
                        )

        except Exception as e:  # noqa: BLE001 - critical trade monitoring
            # Trade monitoring errors are CRITICAL - trades may be unprotected
            if error_service:
                from services.error_service import ErrorSeverity

                await error_service.report_error(
                    exception=e,
                    context="trade_monitoring",
                    severity=ErrorSeverity.CRITICAL,
                    notify_user=True,
                    error_code="TRADE_MONITORING_FAILED",
                    details={"ticker": ticker, "price": price},
                )
            else:
                log_error(f"Error in trade monitoring: {e}")

    # Log the update
    log_debug(f"Price update: {ticker} ${price:.2f} {source}")

    return result
