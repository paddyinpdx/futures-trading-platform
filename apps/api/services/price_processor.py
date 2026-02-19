"""
Price Processor Service

Single entry point for processing price updates from any source (TradingView, IBKR).
Handles broadcasting and triggering trade monitoring. DB writes are handled by
PriceService's batch flush loop.
"""

from datetime import datetime
from typing import Optional

import pytz

from domain.types import PriceUpdateResultDict, TradeRow, TradingEngineProtocol
from events import PriceUpdatedEvent, get_event_bus
from utils.instruments import is_market_hours_for_ticker
from utils.logger import log_debug, log_error, log_info
from services.tts_service import announce
from utils.tts_formatters import format_trade_close_for_tts, format_trade_open_for_tts


async def process_price_update(
    ticker: str,
    price: float,
    source: str,
    trading_engine: Optional[TradingEngineProtocol] = None,
) -> PriceUpdateResultDict:
    """
    Process a price update from any source.

    This is the single entry point for all price updates. It handles:
    1. Broadcast to WebSocket clients
    2. Trigger trade monitoring (if market hours for this ticker)

    DB writes are handled separately by PriceService's batch flush loop.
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

    # 1. Publish price event (subscriber handles WebSocket broadcast)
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

    # 2. Trigger trade monitoring (if market hours for this ticker)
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
                    announce(format_trade_open_for_tts(trade), icons="⚡")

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
                    announce(msg)

        except Exception as e:  # noqa: BLE001 - critical trade monitoring
            log_error(f"Error in trade monitoring: {e}")

    # Log the update
    log_debug(f"Price update: {ticker} ${price:.2f} {source}")

    return result
